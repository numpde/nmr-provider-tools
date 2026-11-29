"""The native owner expires cached bytes while its API owner is stopped."""

import json
from contextlib import suppress
import os
import pathlib
import select
import signal
import socket
import subprocess
import sys
import time
import tempfile
import unittest

from tests.fakes.runner import RunningSupervisor
from provider_core.runner_protocol import LifecycleRejected, receive_document, send_document
from provider_core.source_cache import WorkspaceSupervisor


WORKER = r'''
import argparse, hashlib, json, os, signal, socket, sys, time
import provider_core.source_cache as source_cache_module
from provider_core.source_cache import SourceCache
from provider_core.runner_protocol import LifecycleRejected
from provider_core.upload_file import UploadFileReadFailed
parser = argparse.ArgumentParser()
parser.add_argument('--session-fd', type=int)
parser.add_argument('--lease-fd', type=int)
parser.add_argument('--operation')
parser.add_argument('--source-cache-fd', type=int)
args = parser.parse_args()
control = socket.socket(fileno=args.source_cache_fd)
cache = SourceCache(control)
payload = b'private-source-bytes'
with socket.socket(fileno=args.session_fd) as science:
    stream = science.makefile('rwb', buffering=0)
    while command := stream.readline():
        mode = command.strip()
        if mode == b'exit':
            control.close()
            time.sleep(0.1)
            break
        expires = time.monotonic() + 3.5
        if mode == b'bad-open':
            receive = source_cache_module.receive_document
            grants = []
            def corrupt(*args, **kwargs):
                value = receive(*args, **kwargs)
                grants.append(value)
                return dict(value, kind='unexpected')
            source_cache_module.receive_document = corrupt
            try:
                cache.open(expires_at=expires)
            except LifecycleRejected as original:
                assert cache.control_failure is original
            else:
                raise AssertionError('Invalid grant was accepted')
            finally:
                source_cache_module.receive_document = receive
            for action in (cache.close, lambda: cache.open(expires_at=expires + 100)):
                try: action()
                except LifecycleRejected: pass
                else: raise AssertionError('Unresolved grant authorized another action')
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            stream.write(json.dumps(dict(grants[0], pid=os.getpid(), unresolved=True)).encode() + b'\n')
            while True: time.sleep(1)
        opened = cache.open(expires_at=expires)
        name = cache.create_file(expected_bytes=len(payload), expected_hash='sha256:' + hashlib.sha256(payload).hexdigest())
        if mode == b'partial':
            write = os.write
            writes = []
            failure = OSError('Injected failure after the real prefix write')
            def fail_after_prefix(fd, data):
                if not writes:
                    writes.append(write(fd, data[:2]))
                    return writes[0]
                raise failure
            os.write = fail_after_prefix
            try:
                cache.write(name=name, chunk=payload)
            except OSError as observed:
                assert observed is failure
            else:
                raise AssertionError('Partial write did not fail')
            finally:
                os.write = write
            for action in (lambda: cache.finish(name=name), lambda: cache.write(name=name, chunk=payload)):
                try: action()
                except UploadFileReadFailed as rejected: assert rejected.cause is failure
                else: raise AssertionError('Partial file produced a receipt or accepted a replay')
            cache.abort(name=name)
        else:
            cache.write(name=name, chunk=payload)
        if mode == b'policy':
            import errno, ctypes, subprocess, threading
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as pool:
                assert list(pool.map(lambda value: value + 1, range(4))) == [1, 2, 3, 4]
            for start in (os.fork, lambda: os.posix_spawn(sys.executable, [sys.executable, '-c', 'pass'], os.environ),
                          lambda: subprocess.Popen([sys.executable, '-c', 'pass'])):
                try:
                    child = start()
                except OSError as cause:
                    assert cause.errno == errno.EPERM
                else:
                    if child == 0: os._exit(90)
                    if isinstance(child, int): os.waitpid(child, 0)
                    else: child.wait()
                    raise AssertionError('Source worker created another process')
            libc = ctypes.CDLL(None, use_errno=True)
            result = libc.syscall(56, signal.SIGCHLD, 0, 0, 0, 0)
            if result == 0: os._exit(90)
            if result > 0: os.waitpid(result, 0)
            assert result == -1 and ctypes.get_errno() == errno.EPERM
            assert libc.syscall(435, 0, 0) == -1 and ctypes.get_errno() == errno.ENOSYS
        if mode in (b'warm', b'partial', b'policy'):
            if mode in (b'warm', b'policy'): receipt = cache.finish(name=name)
            cache.close()
        else:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stream.write(json.dumps(dict(opened, pid=os.getpid(), name=name)).encode() + b'\n')
        if mode not in (b'warm', b'partial', b'policy'):
            while True: time.sleep(1)
'''


PROVIDER = r'''
import json, os, socket, sys
from provider_core.runner_session import RunnerSession
path, lock_device, lock_inode = sys.argv[1:4]
mode = sys.argv[4] if len(sys.argv) > 4 else 'held'
session = RunnerSession(path, role='fixture', expected_lock_identity=(int(lock_device), int(lock_inode)), startup_seconds=5, retirement_seconds=5)
session.connect()
session.science.settimeout(5)
stream = session.science.makefile('rwb', buffering=0)
stream.write(mode.encode() + b'\n')
opened = json.loads(stream.readline())
descriptors = []
for name in os.listdir('/proc/self/fd'):
    try: descriptors.append(os.readlink('/proc/self/fd/' + name))
    except FileNotFoundError: pass
print(json.dumps(dict(opened, provider_fds=descriptors)), flush=True)
sys.stdin.buffer.read(1)
session.observe_retirement()
print(json.dumps(dict(reason=session.retirement.reason, scratch_released=session.retirement.scratch_released)), flush=True)
session.close()
'''


class SourceCacheOwnerTests(unittest.TestCase):
    def supervisor(self):
        runner = RunningSupervisor(
            operation_seconds=None,
            worker_argv=(sys.executable, '-B', '-c', WORKER),
            source_cache=True,
        )

        self.addCleanup(runner.close)

        return runner

    def test_stopped_provider_cannot_keep_native_source_file_alive(self):
        runner = self.supervisor()
        lease = (runner.endpoint / '.owner-session.lock').stat()

        provider = subprocess.Popen(
            [sys.executable, '-B', '-c', PROVIDER, str(runner.socket_path), str(lease.st_dev), str(lease.st_ino)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        stopped = False

        try:
            opened = json.loads(provider.stdout.readline())
            source_file_path = pathlib.Path(opened['directory']) / opened['name']

            self.assertEqual(b'private-source-bytes', source_file_path.read_bytes())
            self.assertFalse(any((opened['workspace'] in descriptor_target) for descriptor_target in opened['provider_fds']))
            child_pidfd = os.pidfd_open(opened['pid'])

            try:
                os.kill(provider.pid, signal.SIGSTOP)
                stopped = True

                while (source_file_path.exists() and (time.monotonic() < opened['expires_at'])):
                    time.sleep(0.01)

                self.assertFalse(source_file_path.exists())
                self.assertLess(time.monotonic(), opened['expires_at'])

                with self.assertRaises(ProcessLookupError):
                    signal.pidfd_send_signal(child_pidfd, 0)

                self.assertIsNone(provider.poll())
                os.kill(provider.pid, signal.SIGCONT)
                stopped = False
                stdout, stderr = provider.communicate(b'x', timeout=5)

                self.assertEqual(0, provider.returncode, stderr.decode())
                self.assertEqual({'reason': 'source_deadline', 'scratch_released': True}, json.loads(stdout))
                self.assertEqual([], list(runner.scratch.iterdir()))
            finally:
                os.close(child_pidfd)
        finally:
            if stopped:
                os.kill(provider.pid, signal.SIGCONT)

            if provider.poll() is None:
                provider.kill()

            provider.communicate(timeout=5)

    def test_ordinary_worker_group_reaps_a_forked_reader_before_scratch_release(self):
        worker = r"""
import argparse, json, os, signal, socket, time
p = argparse.ArgumentParser()
p.add_argument('--session-fd', type=int)
p.add_argument('--lease-fd', type=int)
p.add_argument('--operation')
a = p.parse_args()
f = open('source', 'w+b')
f.write(b'private-source-bytes'); f.flush(); f.seek(0)
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        f.seek(0); assert f.read() == b'private-source-bytes'; time.sleep(.01)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
s = socket.socket(fileno=a.session_fd)
s.sendall(json.dumps({'descendant': child, 'path': os.path.abspath('source')}).encode() + b'\n')
while True: time.sleep(1)
"""

        runner = RunningSupervisor(operation_seconds=None, worker_argv=(sys.executable, '-B', '-c', worker))

        self.addCleanup(runner.close)
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)
        session.connect()

        with session.science.makefile('rb') as stream:
            opened = json.loads(stream.readline())

        descriptor = os.pidfd_open(opened['descendant'])

        try:
            self.assertTrue(pathlib.Path(opened['path']).exists())
            session.retire()
            self.assertTrue(session.retirement.scratch_released)

            with self.assertRaises(ProcessLookupError):
                signal.pidfd_send_signal(descriptor, 0)

            self.assertFalse(pathlib.Path(opened['path']).exists())
        finally:
            with suppress(ProcessLookupError):
                signal.pidfd_send_signal(descriptor, signal.SIGKILL)

            os.close(descriptor)

    def test_cache_profile_allows_threads_and_refuses_process_creation(self):
        runner = self.supervisor()
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)
        session.connect()

        with session.science.makefile('rwb', buffering=0) as stream:
            pids = []

            for _ in range(2):
                stream.write(b'policy\n')
                policy_reply = stream.readline()

                if not policy_reply:
                    session.retire()
                    runner.close()
                    self.fail(runner.diagnostic.decode(errors="replace"))

                opened = json.loads(policy_reply)

                pids.append(opened['pid'])
                self.assertFalse(pathlib.Path(opened['directory']).exists())

            self.assertEqual(pids[0], pids[1])

        session.retire()
        self.assertTrue(session.retirement.scratch_released)

    def test_successful_workspace_removal_keeps_the_same_native_child(self):
        runner = self.supervisor()
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)
        session.connect()
        session.science.settimeout(5)
        stream = session.science.makefile('rwb', buffering=0)

        try:
            observed = []

            for _ in range(2):
                stream.write(b'warm\n')
                opened = json.loads(stream.readline())

                self.assertFalse(pathlib.Path(opened['directory']).exists())
                observed.append(opened)

            self.assertEqual(observed[0]['pid'], observed[1]['pid'])
            self.assertNotEqual(observed[0]['workspace'], observed[1]['workspace'])
        finally:
            stream.close()

            session.request_stop()
            session.observe_retirement()

        self.assertTrue(session.retirement.scratch_released)

    def test_partial_write_cannot_issue_a_receipt_or_accept_a_replayed_chunk(self):
        runner = self.supervisor()
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)
        session.connect()
        session.science.settimeout(5)
        stream = session.science.makefile('rwb', buffering=0)

        try:
            stream.write(b'partial\n')
            failed = json.loads(stream.readline())

            self.assertFalse(pathlib.Path(failed['directory']).exists())
            stream.write(b'warm\n')
            following = json.loads(stream.readline())

            self.assertEqual(failed['pid'], following['pid'])
        finally:
            stream.close()
            session.request_stop()
            session.observe_retirement()

    def test_invalid_open_receipt_keeps_the_original_runner_deadline(self):
        runner = self.supervisor()
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)
        session.connect()
        session.science.settimeout(5)
        stream = session.science.makefile('rwb', buffering=0)

        try:
            stream.write(b'bad-open\n')
            observed = json.loads(stream.readline())

            self.assertTrue(observed['unresolved'])
            session.observe_retirement()
            self.assertEqual('source_deadline', session.retirement.reason)
            self.assertTrue(session.retirement.scratch_released)
            self.assertFalse(pathlib.Path(observed['directory']).exists())
            self.assertLess(time.monotonic(), observed['expires_at'])
        finally:
            stream.close()

    def test_source_control_closure_does_not_turn_normal_child_exit_into_failure(self):
        runner = self.supervisor()

        for _ in range(2):
            session = runner.session(startup_seconds=5, retirement_seconds=5)

            try:
                session.connect()
                session.science.sendall(b'exit\n')
                session.observe_retirement()
                self.assertEqual('exited', session.retirement.reason)
                self.assertEqual(0, session.retirement.returncode)
                self.assertTrue(session.retirement.scratch_released)
                self.assertIsNone(runner.supervisor_process.poll())
            finally:
                session.close()

class SourceCacheControlTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary.cleanup)
        self.directory_fd = os.open(self.temporary.name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)

        self.addCleanup(os.close, self.directory_fd)
        self.parent, self.child = socket.socketpair()

        self.addCleanup(self.parent.close)
        self.addCleanup(self.child.close)

        self.owner = WorkspaceSupervisor(
            self.parent,
            directory_fd=self.directory_fd,
            directory=self.temporary.name,
            retirement_seconds=1,
            exchange_seconds=1,
        )

    def open_workspace(self):
        expires_at = time.monotonic() + 10

        send_document(self.child, {'kind': 'workspace_open', 'expires_at': expires_at}, deadline=expires_at)
        self.owner.ready(select.EPOLLIN, now=time.monotonic())
        self.owner.ready(select.EPOLLOUT, now=time.monotonic())

        return receive_document(self.child, deadline=expires_at)

    def test_partial_control_frame_cannot_block_the_runner_indefinitely(self):
        self.child.sendall(b'\x00\x00')
        now = time.monotonic()

        self.owner.ready(select.EPOLLIN, now=now)

        with self.assertRaises(LifecycleRejected):
            self.owner.check_exchange(now + 1)

        self.assertEqual([], os.listdir(self.directory_fd))

    def test_active_workspace_cannot_be_replaced_with_a_later_deadline(self):
        opened = self.open_workspace()
        original_cutoff = self.owner.next_deadline

        send_document(self.child, {'kind': 'workspace_open', 'expires_at': opened['expires_at'] + 1000}, deadline=opened['expires_at'])

        with self.assertRaises(LifecycleRejected):
            self.owner.ready(select.EPOLLIN, now=time.monotonic())

        self.assertTrue(self.owner.expired(original_cutoff))
        self.assertEqual(1, len(os.listdir(self.directory_fd)))

    def test_removal_receipt_at_cutoff_cannot_preserve_a_warm_child(self):
        opened = self.open_workspace()
        cutoff = self.owner.next_deadline

        os.rmdir(opened['directory'])
        send_document(self.child, {'kind': 'workspace_closed', 'workspace': opened['workspace']}, deadline=opened['expires_at'])

        with self.assertRaises(LifecycleRejected):
            self.owner.ready(select.EPOLLIN, now=cutoff)

        self.assertTrue(self.owner.expired(cutoff))
