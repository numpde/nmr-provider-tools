"""Native-child file custody for one runner-supervised source workspace.

The provider sends bounded chunks, never a path, credential or disk descriptor.
The runner grants the workspace before file creation and keeps its independent
deadline until it confirms removal. An uncertain control exchange is never
replayed; retirement of this child remains the enclosing runner's obligation.
"""

from provider_core.container_guard import require_container

require_container()

import hashlib
import json
import os
import select
import socket
import stat
import struct
import time
from dataclasses import dataclass
from uuid import uuid4

from provider_core.runner_protocol import MAXIMUM_CONTROL_BYTES, LifecycleRejected, receive_document, send_document
from provider_core.tools import require_positive_number
from provider_core.time_limits import require_positive_seconds
from provider_core.type_requirements import require_type
from provider_core.upload_file import UploadFileReadFailed


# The installed scientific worker has one native cache owner for its lifetime.
# Local readers outside that managed worker retain their explicit fd/path API.
_reader_owner = None


def current_reader_owner():
    return _reader_owner


@dataclass(frozen=True, slots=True)
class _WorkspaceLease:
    identity: str
    leaf: str
    expires_at: float
    stop_at: float


class WorkspaceSupervisor:
    """One runner-owned lease and its nonblocking child control exchange.

    The enclosing runner owns the child and the held operation directory. This
    object registers the deadline before acknowledging creation, and clears it
    only after verifying that the child removed the original workspace. It
    neither reads the provider's retirement stream nor performs scientific I/O.
    Provider policy selects the absolute expiry once; this owner enforces that
    value independently and never renews an active lease or invents another age.
    """

    def __init__(self, control, *, directory_fd, directory, retirement_seconds, exchange_seconds):
        require_positive_seconds(retirement_seconds)
        require_positive_seconds(exchange_seconds)
        self.control = control

        self.control.setblocking(False)
        self.directory_fd = directory_fd
        self.directory = directory
        self.retirement_seconds = retirement_seconds
        self.exchange_seconds = exchange_seconds
        self.lease = None
        self.incoming = bytearray()
        self.outgoing = b""
        self.exchange_deadline = None

    @property
    def events(self):
        events = select.EPOLLIN | select.EPOLLRDHUP | select.EPOLLERR

        return events | select.EPOLLOUT if self.outgoing else events

    @property
    def next_deadline(self):
        deadlines = []

        if self.lease is not None:
            deadlines.append(self.lease.stop_at)

        if self.exchange_deadline is not None:
            deadlines.append(self.exchange_deadline)

        # silent-defaults: allow-contract -- No lease or exchange means no timer; waiting for an event does not extend a deadline.
        return min(deadlines) if deadlines else None

    def expired(self, now):
        return (self.lease is not None) and (now >= self.lease.stop_at)

    def check_exchange(self, now):
        if not ((self.exchange_deadline is None) or (now < self.exchange_deadline)):
            raise LifecycleRejected("Source supervision exchange missed its deadline; retire the child")

    def ready(self, events, *, now):
        if not (self.expired(now) is False):
            raise LifecycleRejected("Source workspace reached its retirement cutoff")

        self.check_exchange(now)

        if not ((events & (select.EPOLLRDHUP | select.EPOLLHUP | select.EPOLLERR)) == 0):
            raise LifecycleRejected("Source supervision channel closed before child retirement")

        if events & select.EPOLLIN:
            self._receive(now)

        if self.outgoing and (events & select.EPOLLOUT):
            try:
                written = self.control.send(self.outgoing)
            except BlockingIOError:
                return

            if not (written != 0):
                raise LifecycleRejected(f"Source supervision reply made no progress; {written=}")

            self.outgoing = self.outgoing[written:]

            if not self.outgoing:
                self.exchange_deadline = None

    def _receive(self, now):
        if not (self.outgoing == b''):
            raise LifecycleRejected("Source supervision received a second request before its original reply")

        try:
            (data, ancillary, flags, _) = self.control.recvmsg(MAXIMUM_CONTROL_BYTES + 5, 0)
        except BlockingIOError:
            return

        if not (data and (not ancillary) and ((flags & socket.MSG_CTRUNC) == 0)):
            raise LifecycleRejected("Source supervision requires a complete control frame without descriptors")

        if not self.incoming:
            self.exchange_deadline = now + self.exchange_seconds

        self.incoming.extend(data)

        if len(self.incoming) < 4:
            return

        length = struct.unpack("!I", self.incoming[:4])[0]

        if not (0 < length <= MAXIMUM_CONTROL_BYTES):
            raise LifecycleRejected(f"Source supervision frame exceeds its single-message bound; {length=}")

        received_frame_bytes = len(self.incoming)

        if not (received_frame_bytes <= (length + 4)):
            raise LifecycleRejected(f"Source supervision frame exceeds its single-message bound; {length=}, {received_frame_bytes=}")

        if len(self.incoming) != (length + 4):
            return

        message = json.loads(self.incoming[4:])

        self.incoming.clear()
        require_type(message, dict, error_factory=LifecycleRejected)
        reply = self._command(message, now=now)

        if not (self.expired(time.monotonic()) is False):
            raise LifecycleRejected("Source workspace creation exhausted its retirement reserve")

        payload = json.dumps(reply, allow_nan=False, separators=(",", ":")).encode("ascii")

        reply_bytes = len(payload)

        if not (reply_bytes <= MAXIMUM_CONTROL_BYTES):
            raise LifecycleRejected(f"Source supervision reply exceeds its frame bound; {reply_bytes=}")

        self.outgoing = struct.pack("!I", len(payload)) + payload

    def _command(self, message, *, now):
        if (set(message) == {"kind", "expires_at"}) and (message["kind"] == "workspace_open"):
            if not (self.lease is None):
                raise LifecycleRejected("The original source workspace is still active")

            expires_at = message["expires_at"]

            require_positive_number(expires_at)
            stop_at = expires_at - self.retirement_seconds

            if not (now < stop_at):
                raise LifecycleRejected("Source lifetime does not leave the runner's retirement reserve")

            identity = uuid4().hex
            leaf = "source-" + identity
            self.lease = _WorkspaceLease(identity, leaf, expires_at, stop_at)

            os.mkdir(leaf, mode=0o700, dir_fd=self.directory_fd)

            return {
                "kind": "workspace_opened",
                "workspace": identity,
                "directory": self.directory + "/" + leaf,
                "expires_at": expires_at,
            }

        if (set(message) == {"kind", "workspace"}) and (message["kind"] == "workspace_closed"):
            lease = self.lease

            if not ((lease is not None) and (message['workspace'] == lease.identity)):
                raise LifecycleRejected("Source removal does not identify the active workspace")

            try:
                os.stat(lease.leaf, dir_fd=self.directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                self.lease = None
            else:
                raise LifecycleRejected("Source workspace still exists; retirement remains required")

            return {"kind": "workspace_closed", "workspace": lease.identity}

        raise LifecycleRejected("Source supervision received an unsupported control message")


@dataclass(slots=True)
class _IncomingFile:
    name: str
    descriptor: int | None
    expected_bytes: int
    expected_hash: str
    digest: object
    received_bytes: int = 0
    close_failure: OSError | None = None
    write_failure: BaseException | None = None

    def close(self):
        if not (self.close_failure is None):
            raise UploadFileReadFailed(
                "Source writer closure is unconfirmed; retire its native process",
                cause=self.close_failure,
            )

        if self.descriptor is None:
            return

        (descriptor, self.descriptor) = (self.descriptor, None)

        try:
            os.close(descriptor)
        except OSError as cause:
            self.close_failure = cause

            raise


class SourceCache:
    """Own native file operations, called serially by the process worker.

    File commands run serially in the native worker. The separate runner can
    terminate this entire process if an OS operation stalls; no provider thread
    retains the file descriptor. The worker must settle its analysis before close().
    """

    def __init__(self, control: socket.socket):
        self.control = control
        self.workspace = None
        self.directory = None
        self.directory_fd = None
        self.expires_at = None
        self.incoming = None
        self.control_failure = None

    def install_reader(self):
        """Bind this process's verified-file reads before starting any science."""
        global _reader_owner

        if not (_reader_owner is None):
            raise RuntimeError("A native source reader owner is already installed")

        _reader_owner = self

    def read(self, files, receipts):
        """Read only this active workspace through its original held directory."""

        if not (self.control_failure is None):
            raise UploadFileReadFailed("Native source workspace control is unresolved", cause=self.control_failure)

        if not (
            (self.directory_fd is not None) and (self.expires_at is not None) and (time.monotonic() < self.expires_at)
        ):
            raise UploadFileReadFailed("Native source workspace is not available for reading")

        if not (files.directory == self.directory):
            raise UploadFileReadFailed("Verified file selection belongs to another native workspace")

        return files._read_from(self.directory_fd, receipts)

    def _exchange(self, message, *, deadline):
        if not (self.control_failure is None):
            raise LifecycleRejected(
                "Source supervision exchange is unresolved; retire this child"
            ) from self.control_failure

        try:
            send_document(self.control, message, deadline=deadline)

            return receive_document(self.control, deadline=deadline)
        except BaseException as cause:
            self.control_failure = cause

            raise

    def open(self, *, expires_at):
        require_positive_number(expires_at)

        if not (self.workspace is None):
            raise LifecycleRejected("The previous source workspace has not been removed")

        opened = self._exchange({"kind": "workspace_open", "expires_at": expires_at}, deadline=expires_at)

        try:
            if not (set(opened) == {'kind', 'workspace', 'directory', 'expires_at'}):
                raise LifecycleRejected("Source owner returned an invalid workspace receipt")

            if not ((opened['kind'] == 'workspace_opened') and (opened['expires_at'] == expires_at)):
                raise LifecycleRejected("Source owner did not acknowledge the requested fixed deadline")

            require_type(opened["workspace"], str, error_factory=LifecycleRejected)
            require_type(opened["directory"], str, error_factory=LifecycleRejected)

            # Retain the grant before opening its directory: even a failed open
            # cannot authorize another workspace while the runner owns this one.
            self.workspace = opened["workspace"]

            self.directory = opened["directory"]
            self.expires_at = opened["expires_at"]
            self.directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except BaseException as cause:
            self.control_failure = cause

            raise

        return opened

    def create_file(self, *, expected_bytes, expected_hash):
        require_type(expected_bytes, int)
        require_type(expected_hash, str)

        if not (expected_bytes >= 0):
            raise ValueError(f"Source file length must be nonnegative; {expected_bytes=}")

        if not ((self.directory_fd is not None) and (self.incoming is None)):
            raise LifecycleRejected("Source workspace must be open without an unfinished file")

        name = "upload-" + uuid4().hex

        descriptor = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=self.directory_fd
        )

        self.incoming = _IncomingFile(name, descriptor, expected_bytes, expected_hash, hashlib.sha256())

        return name

    def _file(self, name):
        incoming = self.incoming

        if not ((incoming is not None) and (incoming.name == name)):
            raise LifecycleRejected("Source request does not identify the original unfinished file")

        return incoming

    def write(self, *, name, chunk):
        require_type(chunk, bytes)
        incoming = self._file(name)

        if not (incoming.write_failure is None):
            raise UploadFileReadFailed(
                "The original source write failed; abort this file or retire its child",
                cause=incoming.write_failure
            )

        if not (incoming.descriptor is not None):
            raise LifecycleRejected("Source file writer is already closed")

        maximum_chunk_bytes = 65536

        if not (0 < len(chunk) <= maximum_chunk_bytes):
            raise ValueError(f"Source chunk must fit {maximum_chunk_bytes=}; received_bytes={len(chunk)}")

        if not ((incoming.received_bytes + len(chunk)) <= incoming.expected_bytes):
            raise ValueError(f"Source bytes exceed the admitted file length; {incoming.expected_bytes=}")

        remaining = memoryview(chunk)

        try:
            while remaining:
                written = os.write(incoming.descriptor, remaining)

                if not (written > 0):
                    raise OSError(f"Source file write made no progress; {written=}")

                remaining = remaining[written:]
        except BaseException as cause:
            incoming.write_failure = cause

            raise

        incoming.received_bytes += len(chunk)

        incoming.digest.update(chunk)

        return len(chunk)

    def finish(self, *, name):
        incoming = self._file(name)

        if not (incoming.write_failure is None):
            raise UploadFileReadFailed(
                "The original source write failed; no receipt can be issued",
                cause=incoming.write_failure
            )

        content_hash = "sha256:" + incoming.digest.hexdigest()

        if not ((incoming.received_bytes == incoming.expected_bytes) and (content_hash == incoming.expected_hash)):
            raise UploadFileReadFailed("Received source file does not match its admitted length and hash")

        incoming.close()
        self.incoming = None

        return {"name": name, "byte_length": incoming.received_bytes, "content_hash": content_hash}

    def abort(self, *, name):
        incoming = self._file(name)

        incoming.close()
        os.unlink(incoming.name, dir_fd=self.directory_fd)
        self.incoming = None

    def close(self):
        if not (self.control_failure is None):
            raise LifecycleRejected(
                "Source supervision is unresolved; retire the original child"
            ) from self.control_failure

        if not (self.incoming is None):
            raise LifecycleRejected("Source workspace still owns an unfinished file")

        if self.workspace is None:
            return

        if not (self.directory_fd is not None):
            raise LifecycleRejected("Source workspace directory closure is unconfirmed; retire this child")

        for name in os.listdir(self.directory_fd):
            observed = os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False)

            if not stat.S_ISREG(observed.st_mode):
                raise LifecycleRejected("Source workspace contains an unexpected non-file entry")

            os.unlink(name, dir_fd=self.directory_fd)

        (descriptor, self.directory_fd) = (self.directory_fd, None)

        os.close(descriptor)
        os.rmdir(self.directory)
        closed = self._exchange({"kind": "workspace_closed", "workspace": self.workspace}, deadline=self.expires_at)

        if not (closed == {'kind': 'workspace_closed', 'workspace': self.workspace}):
            raise LifecycleRejected("Source owner did not acknowledge removal of the original workspace")

        self.workspace = self.directory = self.expires_at = None
