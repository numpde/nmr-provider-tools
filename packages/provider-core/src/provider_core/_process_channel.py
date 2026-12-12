"""Serialized scientific exchange; uncertainty retires the original channel."""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import reprlib
import socket
from threading import Lock
import time

from provider_core.policy_defaults import policy_default
from provider_core.process_wire import RemoteScienceError, frame, receive
from provider_core.time_limits import require_nonnegative_seconds, require_positive_seconds
from provider_core.type_requirements import require_instance, require_type


class _Channel:
    """One bounded request/reply at a time; a lost reply retires the channel."""

    def __init__(
        self,
        sock: socket.socket,
        *,
        exchange_seconds: float = policy_default("process_host", "control_exchange_seconds"),
    ) -> None:
        require_positive_seconds(exchange_seconds)
        self.sock = sock
        self.exchange_seconds = exchange_seconds
        self.lock = Lock()
        self.failure: BaseException | None = None

    def fail(self, cause: BaseException) -> RemoteScienceError:
        if self.failure is None:
            self.failure = cause

        return RemoteScienceError("Scientific process reply is unknown; retain its original work")

    def exchange(self, message, seconds=None, *, accept=None):
        # Framing is a local refusal. Once bytes may have been sent, all
        # failures belong to the original retained request.
        request_frame = frame(message)

        exchange_seconds = self.exchange_seconds if seconds is None else require_nonnegative_seconds(seconds)

        return self.exchange_frame(request_frame, deadline=time.monotonic() + exchange_seconds, accept=accept)

    def exchange_frame(self, request_frame, *, deadline, accept=None):
        remaining = max(0, deadline - time.monotonic())

        if not self.lock.acquire(timeout=remaining):
            raise TimeoutError(f"Scientific channel remained occupied through {deadline=}; no request bytes were sent")

        try:
            if not (self.failure is None):
                raise RemoteScienceError(
                    f"Cannot reuse the scientific channel after {type(self.failure)=}"
                ) from self.failure

            remaining = deadline - time.monotonic()

            if not (0 < remaining):
                raise TimeoutError(f"{deadline=} expired with {remaining=}; no request bytes were sent")

            try:
                self.sock.settimeout(remaining)
                self.sock.sendall(request_frame)
                response_envelope = receive(self.sock, deadline=deadline)

                require_type(response_envelope, dict, error_factory=ValueError)
                require_type(response_envelope.get("ok"), bool, error_factory=ValueError)

                if response_envelope["ok"]:
                    if not (set(response_envelope) == (expected_response_fields := {"ok", "value"})):
                        raise ValueError(f"{reprlib.repr(set(response_envelope))=} ≠ {expected_response_fields=}")

                    return response_envelope["value"] if accept is None else accept(response_envelope["value"])

                if not (set(response_envelope) == (expected_response_fields := {"ok", "error"})):
                    raise ValueError(f"{reprlib.repr(set(response_envelope))=} ≠ {expected_response_fields=}")

                require_instance(response_envelope["error"], BaseException, error_factory=ValueError)
            except BaseException as cause:
                failure = self.fail(cause)

                if not isinstance(cause, Exception):
                    raise

                raise failure from cause

            # A well-formed remote failure is evidence, not a corrupt frame.
            # Mutating callers decide whether their request is now uncertain.
            if not (response_envelope["ok"]):
                raise response_envelope["error"]
        finally:
            self.lock.release()

    def interrupt(self) -> None:
        """Wake owned I/O without closing or reusing its descriptor."""
        self.fail(RemoteScienceError("Scientific communication was interrupted during retirement"))
        self.sock.shutdown(socket.SHUT_RDWR)


def _acknowledged(acknowledgement: None) -> None:
    require_type(acknowledgement, type(None), error_factory=ValueError)
