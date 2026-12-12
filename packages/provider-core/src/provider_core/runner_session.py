"""Retain one control session separately from its scientific endpoint."""

from provider_core.container_guard import require_container

require_container()

from collections.abc import Mapping, Sequence
import os
import socket
import stat
import signal
import time
import errno
import threading
from dataclasses import dataclass
from typing import Self

from provider_core.failure_collection import FailureCollector
from provider_core.runner_protocol import DocumentReader, GreetingReader, LifecycleRejected
from provider_core.tools import require_positive_number
from provider_core.time_limits import require_positive_seconds
from provider_core.type_requirements import require_type


@dataclass(frozen=True, slots=True)
class Retirement:
    returncode: int
    scratch_released: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class OriginalWorkerExit:
    """An exit observed on its original session before local interruption began."""

    role: str
    generation: str
    operation: str
    returncode: int


class RunnerStartupStopped(InterruptedError):
    """The requested stop prevented control connection, including after known refusals."""


class RunnerStartupUnavailable(TimeoutError):
    """The SDK startup deadline expired before any successful control connection."""


class RunnerSession:
    """A synchronous I/O owner, retained by async callers through their original task.

    Construct before starting connect. request_stop retains intent before connection
    and half-closes connected control without waiting for scientific exchange.
    Once connected, the original greeting read keeps its startup deadline; join
    that setup operation before observing retirement or closing the session.
    startup_not_after optionally retains an earlier time.monotonic() deadline
    across lock checks and deferred connect. It caps setup, never later retirement.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        role: str,
        expected_lock_identity: Sequence[int],
        startup_seconds: float,
        retirement_seconds: float,
        startup_not_after: float | None = None,
    ) -> None:
        require_positive_seconds(startup_seconds)
        require_positive_seconds(retirement_seconds)

        if startup_not_after is not None:
            require_positive_number(startup_not_after)

        (self.path, self._startup, self._cleanup) = (str(path), startup_seconds, retirement_seconds)
        self._startup_not_after = startup_not_after

        (self.role, self.expected_lock_identity) = (role, tuple(expected_lock_identity))
        self.control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.science = None
        self.generation = self.operation = self.lock_identity = None
        self.retirement = None
        self._stop_requested = threading.Event()
        self._control_state = threading.Lock()
        self._retirement_reader = threading.Lock()
        self._local_interruption = False
        self._original_exit = None
        self._worker_exit = None
        self._connected = False
        self._observation_failure = None
        self._reconciliation_failure = None
        self._greeting_reader = GreetingReader()
        self._lifecycle_reader = DocumentReader()
        self._connect_started = False

    @classmethod
    def from_config(cls, configuration: Mapping[str, object]) -> Self:
        """Bind a session to the configured runner's private lease identity."""
        lease_path = configuration["lease_file"]
        lease_fd = os.open(lease_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)

        try:
            lease = os.fstat(lease_fd)

            if not (
                stat.S_ISREG(lease.st_mode) and
                (lease.st_uid == os.geteuid()) and
                (stat.S_IMODE(lease.st_mode) == 0o600)
            ):
                raise PermissionError(f"Runner lease should be an owner-only regular file; {lease_path=}, {lease=}")
        finally:
            os.close(lease_fd)

        return cls(
            configuration["socket"],
            role=configuration["role"],
            expected_lock_identity=(lease.st_dev, lease.st_ino),
            startup_seconds=configuration["startup_seconds"],
            retirement_seconds=configuration["retirement_seconds"],
        )

    @property
    def retirement_seconds(self) -> float:
        """Return the configured aggregate allowance for native observation and stop."""

        return self._cleanup

    @property
    def control_connected(self) -> bool:
        """Record successful control connect after setup joins, even after close.

        This proves neither greeting nor retirement. False does not exclude an
        operation after an arbitrary OS connect failure.
        """

        return self._connected

    def connect(self, *, deadline: float | None = None) -> None:
        if self._connect_started:
            raise ValueError(f"{self._connect_started=} should be False before starting control setup")

        self._connect_started = True

        phase_deadline = time.monotonic() + self._startup
        deadline = phase_deadline if deadline is None else min(deadline, phase_deadline)

        if self._startup_not_after is not None:
            deadline = min(deadline, self._startup_not_after)

        self._connect_control(deadline)

        with self._retirement_reader:
            try:
                with self._control_state:
                    self._connected = True

                    if self._stop_requested.is_set():
                        self.control.shutdown(socket.SHUT_WR)

                greeting = self._greeting_reader.receive(self.control, deadline=deadline)

                self._accept_greeting(greeting)
                self.science = self._greeting_reader.take_science()
            except BaseException as cause:
                self._observation_failure = cause

                try:
                    self._greeting_reader.close_science()
                except BaseException as cleanup:
                    raise BaseExceptionGroup(
                        "Runner setup and science endpoint cleanup failed",
                        [cause, cleanup]
                    ) from None

                raise

    def _accept_greeting(self, greeting: dict[str, object]) -> None:
        if (greeting["role"] != self.role) or (tuple(greeting["lock"]) != self.expected_lock_identity):
            raise LifecycleRejected(
                f"{greeting['role']=} should match {self.role=} and "
                f"{tuple(greeting['lock'])=} should match {self.expected_lock_identity=}"
            )

        (self.generation, self.operation) = (greeting["generation"], greeting["operation"])
        self.lock_identity = tuple(greeting["lock"])

    def _connect_control(self, deadline: float) -> None:
        while True:
            startup_stopped = self._stop_requested.is_set()

            if startup_stopped:
                raise RunnerStartupStopped(f"{startup_stopped=} should be False before connecting to the control endpoint")

            startup_remaining_seconds = deadline - time.monotonic()

            if startup_remaining_seconds <= 0:
                raise RunnerStartupUnavailable(f"{startup_remaining_seconds=} should be positive before connecting to the control endpoint")

            self.control.settimeout(startup_remaining_seconds)

            try:
                self.control.connect(self.path)

                return
            except OSError as cause:
                if not (cause.errno in (errno.ENOENT, errno.ECONNREFUSED)):
                    raise

                self._stop_requested.wait(min(0.02, max(0, deadline - time.monotonic())))

    def request_stop(self) -> None:
        with self._control_state:
            self._local_interruption = True

            if not self._stop_requested.is_set():
                self._stop_requested.set()

                if self._connected:
                    self.control.shutdown(socket.SHUT_WR)

    def mark_interruption(self) -> None:
        """Call before the first deliberate science/control close, stop or kill.

        Bindings must also call this before their own internal transport cleanup.
        It records intent without sending a stop or changing an earlier exit fact.
        """

        with self._control_state:
            self._local_interruption = True

    @property
    def original_exit(self) -> OriginalWorkerExit | None:
        """Return the original exit fact; later cleanup cannot establish its cause."""

        with self._control_state:
            return self._original_exit

    def retire(self, *, deadline: float | None = None) -> None:
        if self.retirement is None:
            self.request_stop()

        self.observe_retirement(deadline=deadline)

    def observe_retirement(self, *, deadline: float | None = None) -> Retirement | None:
        """Receive cleanup facts without causing retirement (including cap expiry)."""

        self._observe_lifecycle(deadline, until_retirement=True)

    def observe_exit(self, *, deadline: float) -> OriginalWorkerExit | None:
        """Read confirmed worker exit or final retirement, without requesting stop.

        The async owner waits for readability before starting this bounded frame
        read. An exit notification does not attest scratch cleanup.
        """

        self._observe_lifecycle(deadline, until_retirement=False)

        return self.original_exit

    def _observe_lifecycle(self, deadline: float | None, *, until_retirement: bool) -> None:

        retirement_reader_acquired = self._retirement_reader.acquire(blocking=False)

        if not (retirement_reader_acquired):
            raise LifecycleRejected(f"{retirement_reader_acquired=} should be True before observing retirement")

        try:
            self._observe_retirement(deadline, until_retirement=until_retirement)
        finally:
            self._retirement_reader.release()

    def _observe_retirement(self, deadline: float | None, *, until_retirement: bool) -> None:
        # The original read remains failed. Only explicit continuation of its
        # retained cursor may later establish resource retirement.
        if not (self._observation_failure is None):
            raise LifecycleRejected(
                "Original runner control setup or lifecycle read failed; preserve its cause and reconcile the original cursor without replaying a frame."
            ) from self._observation_failure

        if (self.retirement is None) and (until_retirement or (self._original_exit is None)):
            self.control.settimeout(self._cleanup)

            try:
                phase_deadline = time.monotonic() + self._cleanup
                effective = phase_deadline if deadline is None else min(deadline, phase_deadline)

                while self.retirement is None:
                    lifecycle = self._receive_lifecycle(effective)

                    self._retain_lifecycle(lifecycle)

                    if (not until_retirement) and ((self._original_exit is not None) or (self.retirement is not None)):
                        break
            except Exception as cause:
                # Keep the failed read and its cursor. Reconciliation may consume
                # late bytes, but cannot turn this deadline into on-time success.
                self._observation_failure = cause

                raise

        self._retirement_observation()

    def _retain_lifecycle(self, lifecycle: OriginalWorkerExit | Retirement) -> None:
        with self._control_state:
            if isinstance(lifecycle, OriginalWorkerExit):
                if self._worker_exit is not None:
                    raise LifecycleRejected(f"{self._worker_exit=} should be reported only once")

                self._worker_exit = lifecycle

                if not self._local_interruption:
                    self._original_exit = lifecycle
            else:
                if (
                    (self._worker_exit is not None) and
                    (
                        (lifecycle.reason != "exited") or (lifecycle.returncode != self._worker_exit.returncode)
                    )
                ):
                    raise LifecycleRejected(f"{lifecycle=} should agree with {self._worker_exit=}")

                self.retirement = lifecycle

                if (lifecycle.reason == "exited") and (not self._local_interruption) and (self._original_exit is None):
                    self._original_exit = OriginalWorkerExit(
                        self.role,
                        self.generation,
                        self.operation,
                        lifecycle.returncode
                    )

    def _retirement_observation(self) -> Retirement | None:
        if (self.retirement is not None) and (not self.retirement.scratch_released):
            raise LifecycleRejected(
                f"{self.retirement.scratch_released=} should be True after the child stops",
                returncode=self.retirement.returncode,
                scratch_released=False,
            )

        return self.retirement

    def _receive_lifecycle(self, deadline: float | None) -> OriginalWorkerExit | Retirement:
        retirement_message = self._lifecycle_reader.receive(self.control, deadline=deadline)
        lifecycle = self._decode_lifecycle(retirement_message)
        self._lifecycle_reader = DocumentReader()

        return lifecycle

    def _decode_lifecycle(self, retirement_message: dict[str, object]) -> OriginalWorkerExit | Retirement:
        retirement_fields = set(retirement_message)
        expected_fields = {"kind", "generation", "operation", "returncode"}

        if retirement_message.get("kind") == "retired":
            expected_fields |= {"scratch_released", "reason"}

        if retirement_fields != expected_fields:
            raise LifecycleRejected(f"{retirement_fields=} should match {expected_fields=}")

        if not (retirement_message["kind"] in (expected_kinds := ("exited", "retired"))):
            raise LifecycleRejected(f"{retirement_message['kind']=} should be one of {expected_kinds=}")

        if retirement_message["generation"] != self.generation:
            raise LifecycleRejected(f"{retirement_message['generation']=} should match {self.generation=}")

        if retirement_message["operation"] != self.operation:
            raise LifecycleRejected(f"{retirement_message['operation']=} should match {self.operation=}")

        require_type(
            (retirement_returncode := retirement_message["returncode"]),
            int,
            error_factory=LifecycleRejected,
        )

        (min_returncode, max_returncode) = (1 - signal.NSIG, 255)

        if not (min_returncode <= retirement_returncode <= max_returncode):
            raise LifecycleRejected(f"{retirement_returncode=} should be between {min_returncode=} and {max_returncode=}")

        if retirement_message["kind"] == "exited":
            return OriginalWorkerExit(self.role, self.generation, self.operation, retirement_returncode)

        require_type(retirement_message["scratch_released"], bool, error_factory=LifecycleRejected)

        if not (
            retirement_message["reason"]
            in (expected_reasons := ("exited", "owner_lost", "deadline", "source_deadline", "shutdown"))
        ):
            raise LifecycleRejected(f"{retirement_message['reason']=} should be one of {expected_reasons=}")

        return Retirement(
            retirement_message["returncode"],
            retirement_message["scratch_released"],
            retirement_message["reason"]
        )

    @property
    def lifecycle_reconcilable(self) -> bool:
        """Identify an expired original reader whose stream cursor remains owned."""

        return (
            isinstance(self._observation_failure, TimeoutError) and
            (self._reconciliation_failure is None) and
            self._connected and
            (self.control.fileno() >= 0)
        )

    def reconcile_retirement(self) -> Retirement | None:
        """Poll late bytes on the original cursor without replay or a new budget.

        Call only after the original readers have finished. A valid receipt is
        current resource proof; the original read failure remains unchanged.
        Late greeting recovery never adopts its scientific endpoint.
        """

        if self._reconciliation_failure is not None:
            raise LifecycleRejected("Runner lifecycle continuation already failed") from self._reconciliation_failure

        if not self.lifecycle_reconcilable:
            return self._retirement_observation()

        acquired = self._retirement_reader.acquire(blocking=False)

        if not acquired:
            raise LifecycleRejected(f"Cannot reconcile runner lifecycle with {acquired=}; the original reader still owns the stream")

        try:
            if self.generation is None:
                try:
                    greeting = self._greeting_reader.poll(self.control)
                finally:
                    self._greeting_reader.close_science()

                if greeting is None:
                    return None

                self._accept_greeting(greeting)

            while self.retirement is None:
                retirement_message = self._lifecycle_reader.poll(self.control)

                if retirement_message is None:
                    return None

                lifecycle = self._decode_lifecycle(retirement_message)
                self._lifecycle_reader = DocumentReader()

                self._retain_lifecycle(lifecycle)

            return self._retirement_observation()
        except Exception as cause:
            self._reconciliation_failure = cause

            raise
        finally:
            self._retirement_reader.release()

    def close_science(self) -> None:
        """Release scientific endpoints while retaining only lifecycle evidence."""

        if self.science is not None:
            self.science.close()

        self._greeting_reader.close_science()

    def close(self) -> None:
        """Attempt both endpoint closes before reporting their original failures."""
        self.mark_interruption()
        failures = FailureCollector(message="Runner session socket cleanup failed")

        with failures.capture():
            self.close_science()

        with failures.capture():
            self.control.close()

        failures.raise_if_any()
