"""Real child processes exercise lifecycle without importing scientific libraries."""

import os
import subprocess
import sys
import tempfile
import time
import pathlib

from provider_core.runner_session import RunnerSession


def make_scientific_session(test_case):
    """Retain a restricted scientific runner and its fresh, unconnected session."""
    runner = RunningSupervisor(
        operation_seconds=None,
        role="science",
        worker_argv=(sys.executable, "-I", "-B", "-m", "provider_core.process_worker"),
        environment={"PROVIDER_CORE_IN_CONTAINER": os.environ["PROVIDER_CORE_IN_CONTAINER"]},
    )
    test_case.addCleanup(runner.close)
    session = runner.session(startup_seconds=5, retirement_seconds=5)
    test_case.addCleanup(session.close)

    return runner, session


WORKER = """
import argparse, json, os, signal, socket, stat, sys, time
parser = argparse.ArgumentParser()
parser.add_argument('--session-fd', type=int)
parser.add_argument('--lease-fd', type=int)
parser.add_argument('--operation')
args = parser.parse_args()
with socket.socket(fileno=args.session_fd) as channel:
    command = channel.recv(1)
    if command:
        print('event=fixture_scientific_input operation=' + args.operation, file=sys.stderr, flush=True)
    if command in (b'H', b'E'):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if command == b'C':
        os.chmod('.', 0)
    channel.sendall(str(os.getpid()).encode() + b'\\n')
    if command == b'R':
        while channel.recv(1):
            channel.sendall(str(os.getpid()).encode() + b'\\n')
    if command == b'D':
        sockets = []
        for leaf in os.listdir('/proc/self/fd'):
            try:
                if stat.S_ISSOCK(os.fstat(int(leaf)).st_mode): sockets.append(int(leaf))
            except OSError: pass
        lease = os.fstat(args.lease_fd)
        channel.sendall(json.dumps({'sockets': sockets, 'science': args.session_fd,
                                   'lock': [lease.st_dev, lease.st_ino]}).encode() + b'\\n')
    if command == b'E':
        channel.shutdown(socket.SHUT_RDWR)
        channel.close()
        while True: time.sleep(1)
    if command == b'H':
        while True: time.sleep(1)
    if command == b'F':
        channel.sendall(b'\\x00\\x00')
        raise SystemExit(9)
"""


class RunningSupervisor:
    """Own one disposable supervisor and its private filesystem grant."""

    # silent-defaults: allow-contract -- The ordinary supervisor is bounded and inherits its environment; callers explicitly select owner-session lifetime or a restricted environment.
    def __init__(self, *, operation_seconds=5, role="fixture", worker_argv=None, environment=None, source_cache=False):
        self.role = role
        self.environment = environment
        self._closed = False
        self.temporary = tempfile.TemporaryDirectory(prefix="runner-")
        self.root = pathlib.Path(self.temporary.name)
        self.endpoint = self.root / "endpoint"
        self.scratch = self.root / "scratch"

        self.endpoint.mkdir(mode=0o700)
        self.scratch.mkdir(mode=0o700)
        self.status = self.root / "status"

        self.status.mkdir(mode=0o700)
        (self.endpoint / ".owner-session.lock").touch(mode=0o600)
        self.socket_path = self.endpoint / "runner.sock"

        # silent-defaults: allow-contract -- This fixture's explicit None selects owner-session lifetime; numeric budgets select the finite CLI.
        lifetime = ["--owner-session-lifetime"] if operation_seconds is None else ["--operation-seconds", str(operation_seconds)]

        # silent-defaults: allow-contract -- Absent synthetic worker argv selects this fixture worker; nonempty argv injects an explicit fault.
        self.command = [
            sys.executable,
            "-m",
            "provider_core.runner",
            "--role",
            self.role,
            "--socket",
            str(self.socket_path),
            "--scratch",
            str(self.scratch),
            "--status-directory",
            str(self.status),
            *lifetime,
            "--startup-seconds",
            "1",
            "--terminate-seconds",
            "0.1",
            "--kill-seconds",
            "1",
            "--cleanup-seconds",
            "1",
            *(["--source-cache"] if source_cache else []),
            "--",
            *(worker_argv or [sys.executable, "-c", WORKER])
        ]

        self._start()

    def _start(self):
        self.supervisor_process = subprocess.Popen(
            self.command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=self.environment,
        )

        deadline = time.monotonic() + 5

        while not self.socket_path.exists():
            if (self.supervisor_process.poll() is not None) or (time.monotonic() > deadline):
                self.close()
                raise RuntimeError("Disposable supervisor did not open its endpoint")

            time.sleep(0.01)

    def restart_with_fresh_scratch(self):
        """Fixture supplies a new scratch grant; this does not prove Docker teardown."""
        self.supervisor_process.communicate(timeout=2)
        self.socket_path.unlink()
        self.scratch = self.root / "successor-scratch"

        self.scratch.mkdir(mode=0o700)
        self.command[self.command.index("--scratch") + 1] = str(self.scratch)

        self._start()

    def session(self, **budgets):
        observed = (self.endpoint / ".owner-session.lock").stat()

        return RunnerSession(self.socket_path, role=self.role, expected_lock_identity=(observed.st_dev, observed.st_ino), **budgets)

    def close(self):
        if self._closed:
            return

        self._closed = True

        if self.supervisor_process.poll() is None:
            self.supervisor_process.terminate()

        try:
            (_, self.diagnostic) = self.supervisor_process.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            self.supervisor_process.kill()
            (_, self.diagnostic) = self.supervisor_process.communicate(timeout=3)

            raise
        finally:
            self.temporary.cleanup()


# silent-defaults: allow-contract -- The fixture uses a fixed control command unless a scenario selects another.
def worker_pid(channel, command=b"S"):
    channel.settimeout(2)
    channel.sendall(command)
    pid_reply_buffer = bytearray()

    while not pid_reply_buffer.endswith(b"\n"):
        part = channel.recv(1)

        if not (part):
            raise RuntimeError("Scientific child closed before reporting its process identity")

        pid_reply_buffer.extend(part)

    return int(pid_reply_buffer)
