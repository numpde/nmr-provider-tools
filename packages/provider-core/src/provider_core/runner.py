"""Serial fresh-child ownership with a separate lifecycle control channel.

Adapted from NMRPeak 1697dc84dd1d76ae25b04efc8183fd80614000e5,
nmrpeak_provider/owner_session_supervisor.py: held-directory endpoint admission,
exclusive lease, epoll/pidfd observation and bounded TERM/KILL/reap. Here the
lease is inherited by the child and science uses an independent socketpair.
The binding supplies fixed argv; no peer can select an executable or deadline.
"""

from provider_core.container_guard import require_container

require_container()

import argparse
import ctypes
import errno
import fcntl
import logging
import os
import reprlib
import select
import signal
import socket
import stat
import subprocess
import time
import uuid
import pathlib

from provider_core.runner_protocol import RetirementUnconfirmed, send_document, send_greeting
from provider_core.time_limits import require_positive_seconds
from provider_core.process_status import ProcessStatus
from provider_core.source_cache import WorkspaceSupervisor

# Use a fixed diagnostic role for the reusable session owner.
# repo-check: allow-module-constant
LOGGER = logging.getLogger("provider_core.runner")

# One fixed lock leaf owns the exclusive runner session.
# repo-check: allow-module-constant
LOCK_NAME = ".owner-session.lock"


def _private_directory(directory_path):
    if (not directory_path.is_absolute()) or (directory_path.resolve() != directory_path):
        raise ValueError(f"{reprlib.repr(directory_path)=} should be absolute and canonical")

    directory_fd = os.open(directory_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)

    try:
        directory_metadata = os.fstat(directory_fd)

        expected_directory_mode = 0o700

        if (
            (directory_metadata.st_uid != (caller_uid := os.geteuid())) or
            (
                stat.S_IMODE(directory_metadata.st_mode) != expected_directory_mode
            )
        ):
            raise PermissionError(
                f"{reprlib.repr(directory_path)=} should be owned by {caller_uid=} with {expected_directory_mode=:#o}; "
                f"{directory_metadata.st_uid=}, {stat.S_IMODE(directory_metadata.st_mode)=:#o}"
            )

        return directory_fd
    except BaseException:
        os.close(directory_fd)
        raise


def _lease(parent):
    lease_fd = os.open(LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)

    try:
        lease_metadata = os.fstat(lease_fd)

        if not stat.S_ISREG(lease_metadata.st_mode):
            raise PermissionError(f"{lease_fd=} should reference a regular file; {lease_metadata.st_mode=:#o}")

        expected_uid = os.geteuid()

        if not (lease_metadata.st_uid == expected_uid):
            raise PermissionError(f"{lease_metadata.st_uid=} should match {expected_uid=}")

        expected_lease_mode = 0o600

        if not (stat.S_IMODE(lease_metadata.st_mode) == expected_lease_mode):
            raise PermissionError(f"{stat.S_IMODE(lease_metadata.st_mode)=:#o} should match {expected_lease_mode=:#o}")

        fcntl.flock(lease_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        return (lease_fd, (lease_metadata.st_dev, lease_metadata.st_ino))
    except BaseException:
        os.close(lease_fd)
        raise


def _unlink_socket(parent, name, identity=None):
    try:
        socket_metadata = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return

    if not stat.S_ISSOCK(socket_metadata.st_mode):
        raise PermissionError(f"{reprlib.repr(name)=} should reference a socket; {socket_metadata.st_mode=:#o}")

    expected_uid = os.geteuid()

    if not (socket_metadata.st_uid == expected_uid):
        raise PermissionError(f"{socket_metadata.st_uid=} should match {expected_uid=}")

    expected_socket_mode = 0o600

    if not (stat.S_IMODE(socket_metadata.st_mode) == expected_socket_mode):
        raise PermissionError(f"{stat.S_IMODE(socket_metadata.st_mode)=:#o} should match {expected_socket_mode=:#o}")

    if identity is not None:
        socket_identity = (socket_metadata.st_dev, socket_metadata.st_ino)

        if not (socket_identity == identity):
            raise PermissionError(f"{socket_identity=} should match {identity=}")

    os.unlink(name, dir_fd=parent)


class _SourceFilterInstruction(ctypes.Structure):
    _fields_ = (("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("value", ctypes.c_uint))


class _SourceFilterProgram(ctypes.Structure):
    _fields_ = (("length", ctypes.c_ushort), ("instructions", ctypes.POINTER(_SourceFilterInstruction)))


def _restrict_source_worker():
    """Keep source fds in one process while allowing shared-fd thread pools.

    This pre-exec hook runs in the dedicated, single-threaded runner's fresh
    child, before any contribution code or threads. Linux seccomp filters only
    process creation; it is not a sandbox for hostile scientific code. Native
    source readers must still join their owned threads before warm cache close.
    See https://docs.kernel.org/userspace-api/seccomp_filter.html .
    """

    # Linux x86-64 seccomp_data: arch at 4, syscall number at 0, args[0] at 16.
    # Deny alternate syscall ABIs; clone3 cannot inspect pointer-backed flags,
    # so ENOSYS requests libc's ordinary clone fallback for pthread creation.
    deny = 0x00050000 | errno.EPERM

    unavailable = 0x00050000 | errno.ENOSYS
    allow = 0x7FFF0000
    thread_with_shared_files = 0x00010000 | 0x00000400  # CLONE_THREAD | CLONE_FILES

    instructions = (
        (0x20, 0, 0, 4),
        (0x15, 1, 0, 0xC000003E),  # AUDIT_ARCH_X86_64
        (0x06, 0, 0, 0x80000000),  # KILL_PROCESS for another syscall ABI
        (0x20, 0, 0, 0),
        (0x35, 0, 1, 0x40000000),  # x32 syscall bit
        (0x06, 0, 0, unavailable),
        (0x15, 0, 1, 435),  # clone3
        (0x06, 0, 0, unavailable),
        (0x15, 0, 1, 57),  # fork
        (0x06, 0, 0, deny),
        (0x15, 0, 1, 58),  # vfork
        (0x06, 0, 0, deny),
        (0x15, 1, 0, 56),  # clone
        (0x06, 0, 0, allow),
        (0x20, 0, 0, 16),
        (0x54, 0, 0, thread_with_shared_files),
        (0x15, 1, 0, thread_with_shared_files),
        (0x06, 0, 0, deny),
        (0x06, 0, 0, allow),
    )

    filters = (_SourceFilterInstruction * len(instructions))(
        *(
            _SourceFilterInstruction(*item)
            for item in instructions
        )
    )

    program = _SourceFilterProgram(len(filters), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.restype = ctypes.c_int
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)

    if not (prctl(38, 1, 0, 0, 0) == 0):  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "Cannot prevent source-worker privilege changes")

    if not (prctl(22, 2, ctypes.addressof(program), 0, 0) == 0):  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        raise OSError(ctypes.get_errno(), "Cannot restrict source-worker process creation")


def _enable_child_subreaper():
    """Adopt orphaned worker descendants so their process group can be reaped."""
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.restype = ctypes.c_int
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)

    # The runner is a dedicated process owner. Restrict later waitpid calls to
    # each worker's process group so this does not consume unrelated children.
    if not (prctl(36, 1, 0, 0, 0) == 0):  # PR_SET_CHILD_SUBREAPER
        cause = OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) failed")

        raise RetirementUnconfirmed("Runner cannot adopt native worker descendants.") from cause


def _reap_group_children(process_group):
    while True:
        try:
            (child, _status) = os.waitpid(-process_group, os.WNOHANG)
        except ChildProcessError:
            return
        except InterruptedError:
            continue

        if child == 0:
            return


def _wait_group(worker, deadline):
    process_group = worker.pid

    while True:
        # Popen alone reaps its direct child and owns its public returncode.
        direct_child_exited = (worker.poll() is not None)

        if direct_child_exited:
            _reap_group_children(process_group)

        try:
            os.killpg(process_group, 0)
        except ProcessLookupError:
            # ESRCH confirms the process group has disappeared.
            return True

        remaining = deadline - time.monotonic()

        if remaining <= 0:
            return False

        time.sleep(min(0.01, remaining))


def _signal_group(process_group, signum):
    try:
        os.killpg(process_group, signum)
    except ProcessLookupError:
        # The group is already absent; repeating the signal has no effect.
        pass


def _terminate(worker, terminate_seconds, kill_seconds):
    # Workers start a new session, so their ordinary fork/exec descendants keep
    # this process group. Deliberately detached descendants are unsupported.
    process_group = worker.pid

    term_deadline = time.monotonic() + terminate_seconds
    kill_deadline = term_deadline + kill_seconds

    _signal_group(process_group, signal.SIGTERM)

    if not _wait_group(worker, term_deadline):
        _signal_group(process_group, signal.SIGKILL)

        if not _wait_group(worker, kill_deadline):
            raise RetirementUnconfirmed("Native child group did not exit after TERM/KILL; replacement remains blocked.")

    return worker.returncode


def _watch(worker, control, shutdown, deadline, status, source_owner=None):
    pidfd = os.pidfd_open(worker.pid)

    try:
        with select.epoll() as events:
            events.register(pidfd, select.EPOLLIN)
            events.register(control.fileno(), select.EPOLLRDHUP | select.EPOLLHUP | select.EPOLLERR)
            events.register(shutdown, select.EPOLLIN)

            if source_owner is not None:
                events.register(source_owner.control.fileno(), source_owner.events)

            while True:
                status.refresh("working")
                wait = 5

                if source_owner is not None:
                    now = time.monotonic()

                    if source_owner.expired(now):
                        return "source_deadline"

                    source_owner.check_exchange(now)

                    if source_owner.next_deadline is not None:
                        wait = min(wait, max(0, source_owner.next_deadline - now))

                if deadline is not None:
                    wait = min(wait, max(0, deadline - time.monotonic()))

                observed = dict(events.poll(wait))

                if shutdown in observed:
                    return "shutdown"

                if pidfd in observed:
                    worker.wait()

                    return "exited"

                if control.fileno() in observed:
                    return "owner_lost"

                if source_owner is not None:
                    now = time.monotonic()

                    if source_owner.expired(now):
                        return "source_deadline"

                    source_owner.check_exchange(now)
                    source_events = observed.get(source_owner.control.fileno())

                    if source_events is not None:
                        if source_events & (select.EPOLLRDHUP | select.EPOLLHUP):
                            # Kernel FD closure can precede the child's pidfd
                            # notification. Keep its original expiry, but stop
                            # accepting source requests and let native exit or
                            # the existing deadline settle the child.
                            events.unregister(source_owner.control.fileno())

                            source_owner.control.close()
                        else:
                            source_owner.ready(source_events, now=now)
                            events.modify(source_owner.control.fileno(), source_owner.events)

                if (deadline is not None) and (time.monotonic() >= deadline):
                    return "deadline"
    finally:
        os.close(pidfd)


def _remove_scratch(parent, name, deadline):
    """Delete only the reaped child's tree, checking the bound between entries."""

    cleanup_observed_at = time.monotonic()

    if not (cleanup_observed_at < deadline):
        raise TimeoutError(f"{cleanup_observed_at=} should precede {deadline=} while removing {reprlib.repr(name)=}")

    observed = os.stat(name, dir_fd=parent, follow_symlinks=False)

    if not stat.S_ISDIR(observed.st_mode):
        os.unlink(name, dir_fd=parent)

        return

    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)

    try:
        with os.scandir(child) as scratch_entries:
            for entry in scratch_entries:
                _remove_scratch(child, entry.name, deadline)
    finally:
        os.close(child)

    os.rmdir(name, dir_fd=parent)


def _operation(control, *, generation, lock_identity, lease, scratch_fd, argv, options, shutdown, status):
    operation = uuid.uuid4().hex
    worker = None
    science = child = None
    source_control = source_child = source_owner = None
    source_directory_fd = None
    created = False
    greeting_delivered = False
    shutdown_requested = False

    try:
        started = time.monotonic()
        operation_deadline = None
        greeting_deadline = started + options.startup_seconds

        if options.operation_seconds is not None:
            operation_deadline = started + options.operation_seconds
            greeting_deadline = min(greeting_deadline, operation_deadline)

        os.mkdir(operation, mode=0o700, dir_fd=scratch_fd)
        created = True
        (science, child) = socket.socketpair()

        # Reference the supervisor's held root, without passing that root FD to
        # the child. It remains valid until this child's cleanup has settled.
        work = f"/proc/{os.getpid()}/fd/{scratch_fd}/{operation}"  # machine-string: subprocess cwd and TMPDIR use this exact held-root proc-fd path.

        environment = os.environ | {"TMPDIR": str(work)}

        child_arguments = (
            *argv,
            "--session-fd",
            str(child.fileno()),
            "--lease-fd",
            str(lease),
            "--operation",
            operation,
        )

        child_descriptors = (child.fileno(), lease)

        if options.source_cache:
            (source_control, source_child) = socket.socketpair()

            source_directory_fd = os.open(
                operation,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=scratch_fd
            )

            source_owner = WorkspaceSupervisor(
                source_control,
                directory_fd=source_directory_fd,
                directory=work,
                retirement_seconds=options.terminate_seconds + options.kill_seconds + options.cleanup_seconds,
                exchange_seconds=options.startup_seconds,
            )

            child_arguments += ("--source-cache-fd", str(source_child.fileno()))
            child_descriptors += (source_child.fileno(),)

        # silent-defaults: allow-contract -- The filter applies only to the explicit source-custody profile.
        worker = subprocess.Popen(
            child_arguments,
            start_new_session=True,
            preexec_fn=_restrict_source_worker if options.source_cache else None,
            pass_fds=child_descriptors,
            close_fds=True,
            cwd=work,
            env=environment,
            stdin=subprocess.DEVNULL,
        )

        child.close()

        if source_child is not None:
            source_child.close()

        LOGGER.info(
            "event=child_started operation=%s pid=%d",  # machine-string: operator event consumers parse these stable event and key=value fields.
            operation,
            worker.pid,
        )

        send_greeting(
            control,
            {
                "kind": "opened",
                "role": options.role,
                "generation": generation,
                "operation": operation,
                "lock": list(lock_identity),
            },
            science,
            deadline=greeting_deadline,
        )

        greeting_delivered = True

        science.close()
        event = _watch(worker, control, shutdown, operation_deadline, status, source_owner)
        shutdown_requested = (event == "shutdown")

        if event == "exited":
            # Report the reaped original before scratch cleanup can fail or stall
            try:
                send_document(
                    control,
                    {
                        "kind": "exited",
                        "generation": generation,
                        "operation": operation,
                        "returncode": worker.returncode,
                    },
                    deadline=time.monotonic() + options.startup_seconds,
                )
            except OSError as delivery:
                # A departed reader cannot prevent cleanup of the reaped child
                LOGGER.warning(
                    "event=exit_delivery_failed operation=%s cause_type=%s errno=%s",  # machine-string: runner events retain operation and delivery failure facts
                    operation,
                    type(delivery).__name__,
                    delivery.errno,
                )

        returncode = _terminate(worker, options.terminate_seconds, options.kill_seconds)

        try:
            _remove_scratch(scratch_fd, operation, time.monotonic() + options.cleanup_seconds)
            created = False
        except (OSError, RecursionError) as cause:
            try:
                send_document(
                    control,
                    {
                        "kind": "retired",
                        "generation": generation,
                        "operation": operation,
                        "returncode": returncode,
                        "scratch_released": False,
                        "reason": event,
                    },
                    deadline=time.monotonic() + options.startup_seconds,
                )
            except OSError as delivery:
                LOGGER.warning(
                    "event=failed_cleanup_delivery operation=%s cause_type=%s errno=%s",  # machine-string: operator event consumers parse these stable event and key=value fields.
                    operation,
                    type(delivery).__name__,
                    delivery.errno,
                )

            raise RetirementUnconfirmed(
                "Native child stopped but scratch cleanup failed; runner admission must stop."
            ) from cause

        control.settimeout(options.startup_seconds)

        try:
            send_document(
                control,
                {
                    "kind": "retired",
                    "generation": generation,
                    "operation": operation,
                    "returncode": returncode,
                    "scratch_released": True,
                    "reason": event,
                },
                deadline=time.monotonic() + options.startup_seconds,
            )
        except OSError as delivery:
            LOGGER.warning(
                "event=retirement_delivery_failed operation=%s child_reaped=true scratch_released=true cause_type=%s errno=%s",  # machine-string: operator event consumers parse these stable event and key=value fields.
                operation,
                type(delivery).__name__,
                delivery.errno,
            )

        LOGGER.info(
            "event=child_retired operation=%s returncode=%d reason=%s",  # machine-string: operator event consumers parse these stable event and key=value fields.
            operation,
            returncode,
            event,
        )

        return shutdown_requested
    except RetirementUnconfirmed:
        # Reap/cleanup already spent its bound. Do not double it or erase the
        # distinct stopped-child/unreleased-scratch observation by retrying.
        raise
    except BaseException as primary:
        try:
            if worker is not None:
                _terminate(worker, options.terminate_seconds, options.kill_seconds)

            if created:
                _remove_scratch(scratch_fd, operation, time.monotonic() + options.cleanup_seconds)
        except BaseException as cleanup:
            raise BaseExceptionGroup(
                "Runner setup and owned child/scratch cleanup both failed",
                [primary, cleanup]
            ) from None

        if (worker is not None) and (not greeting_delivered) and (isinstance(primary, OSError)):
            # A queued caller can leave before its greeting. With its child
            # reaped and scratch removed, this does not poison the supervisor.
            LOGGER.warning(
                "event=opening_delivery_failed operation=%s child_reaped=true scratch_released=true cause_type=%s errno=%s",  # machine-string: operator event consumers parse these stable event and key=value fields.
                operation,
                type(primary).__name__,
                primary.errno,
            )

            return False

        raise
    finally:
        if science is not None:
            science.close()

        if child is not None:
            child.close()

        if source_control is not None:
            source_control.close()

        if source_child is not None:
            source_child.close()

        if source_directory_fd is not None:
            os.close(source_directory_fd)


def serve(options, argv, shutdown):
    """Own the stable endpoint/lease until shutdown; accept only serial operations."""

    if not ((not options.source_cache) or (os.uname().machine == 'x86_64')):
        raise RetirementUnconfirmed("Native source custody currently requires the qualified Linux x86-64 worker profile")

    _enable_child_subreaper()
    parent = _private_directory(options.socket.parent)
    scratch_fd = None
    status_fd = None
    lease = None
    identity = None

    try:
        scratch_fd = _private_directory(options.scratch)
        status_fd = _private_directory(options.status_directory)
        (lease, lock_identity) = _lease(parent)

        status_directory = pathlib.Path(
            f"/proc/self/fd/{status_fd}",  # machine-string: ProcessStatus reads through this exact inherited proc-fd directory.
        )

        status = ProcessStatus(status_directory, options.role)

        status.refresh("starting")

        scratch_entries = os.listdir(scratch_fd)

        if scratch_entries:
            raise RetirementUnconfirmed(f"{reprlib.repr(scratch_entries)=} should be empty before accepting a runner operation")

        if options.socket.name == LOCK_NAME:
            raise ValueError(f"{options.socket.name=} should differ from {LOCK_NAME=}")

        _unlink_socket(parent, options.socket.name)
        generation = uuid.uuid4().hex

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            previous = os.umask(0o177)

            try:
                listener.bind(
                    f"/proc/self/fd/{parent}/{options.socket.name}",  # machine-string: bind through this exact held-parent proc-fd path.
                )
            finally:
                os.umask(previous)

            observed = os.stat(options.socket.name, dir_fd=parent, follow_symlinks=False)
            identity = (observed.st_dev, observed.st_ino)

            listener.listen(1)

            with select.epoll() as events:
                events.register(listener.fileno(), select.EPOLLIN)
                events.register(shutdown, select.EPOLLIN)

                while True:
                    status.refresh("ready")
                    ready = dict(events.poll(5))

                    if shutdown in ready:
                        status.refresh("stopping")

                        return

                    if listener.fileno() not in ready:
                        continue

                    (control, _) = listener.accept()

                    with control:
                        status.refresh("working")

                        if _operation(
                            control,
                            generation=generation,
                            lock_identity=lock_identity,
                            lease=lease,
                            scratch_fd=scratch_fd,
                            argv=argv,
                            options=options,
                            shutdown=shutdown,
                            status=status,
                        ):
                            status.refresh("stopping")

                            return
    finally:
        try:
            if identity is not None:
                _unlink_socket(parent, options.socket.name, identity)
        finally:
            if lease is not None:
                # Never LOCK_UN: a child may still hold this shared open-file description.
                os.close(lease)

            if scratch_fd is not None:
                os.close(scratch_fd)

            if status_fd is not None:
                os.close(status_fd)

            os.close(parent)


def main(arguments=None):
    from provider_core.diagnostic_text import DEFAULT_LOG_LEVEL, configure_logging

    parser = argparse.ArgumentParser(description="Serve fixed native children on a private lifecycle socket.")

    parser.add_argument("--role", required=True)
    parser.add_argument("--socket", type=pathlib.Path, required=True)
    parser.add_argument("--scratch", type=pathlib.Path, required=True)
    parser.add_argument("--status-directory", type=pathlib.Path, required=True)

    parser.add_argument(
        "--log-level",
        choices=tuple(logging.getLevelNamesMapping()),
        default=DEFAULT_LOG_LEVEL,
        help="Severity for runner lifecycle logs; scientific workers receive their owner's reporting settings over the startup channel.",
    )

    parser.add_argument(
        "--source-cache",
        action="store_true",
        help="Grant the installed worker runner-supervised source workspaces with fixed expiry.",
    )

    lifetime = parser.add_mutually_exclusive_group(required=True)

    lifetime.add_argument("--operation-seconds", type=float)

    lifetime.add_argument(
        "--owner-session-lifetime",
        action="store_true",
        help="Use control-owner lifetime instead of an elapsed operation cap.",
    )

    for name in ("startup", "terminate", "kill", "cleanup"):
        parser.add_argument(
            f"--{name}-seconds",  # machine-string: argparse registers the literal option name; expression labels would change the accepted CLI.
            type=float,
            required=True,
        )

    parser.add_argument("worker", nargs=argparse.REMAINDER)
    options = parser.parse_args(arguments)

    configure_logging(options.log_level)

    if options.operation_seconds is not None:
        require_positive_seconds(options.operation_seconds)

    for seconds in (options.startup_seconds, options.terminate_seconds, options.kill_seconds, options.cleanup_seconds):
        require_positive_seconds(seconds)

    if (not options.worker) or (options.worker[0] != "--") or (len(options.worker) < 2):
        parser.error("Supply one fixed worker command after --.")

    (read_fd, write_fd) = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    previous_wakeup = signal.set_wakeup_fd(write_fd)
    handlers = {}

    try:
        for number in (signal.SIGTERM, signal.SIGINT):
            handlers[number] = signal.signal(number, lambda number, frame: None)

        serve(options, options.worker[1:], read_fd)
    finally:
        signal.set_wakeup_fd(previous_wakeup)

        for (number, handler) in handlers.items():
            signal.signal(number, handler)

        os.close(read_fd)
        os.close(write_fd)


if __name__ == "__main__":
    main()
