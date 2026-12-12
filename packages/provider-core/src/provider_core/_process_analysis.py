"""Analysis reservations and operation evidence for one scientific process."""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
from dataclasses import replace
from functools import partial
import reprlib
from typing import TYPE_CHECKING
from uuid import uuid4

from provider_core._process_channel import _acknowledged
from provider_core._process_cleanup import _ProcessCleanup, _cleanup_observation, _join_originals
from provider_core.diagnostic_reporting import ReportingSettings

from provider_core.hosting import (
    AcceptanceState,
    AdmissionCode,
    AllocationRef,
    CleanupObservation,
    DispatchState,
    Failure,
    Invocation,
    NotAdmitted,
    Observation,
    OperationRef,
    RequestConflict,
    ReservationRef,
    ResourceState,
    ResultRef,
    ResultState,
    StartDeadlineExpired,
    _start_owned_task,
)

from provider_core.process_wire import MAX_PAYLOAD_BYTES, RemoteScienceError, decoded_error_evidence, frame
from provider_core.time_limits import require_nonnegative_seconds
from provider_core.tools import require_running_loop
from provider_core.type_requirements import require_type

if TYPE_CHECKING:
    from provider_core.process_host import ProcessExecutionHost


def _same_failure_evidence(first: Failure, second: Failure) -> bool:
    if first.phase != second.phase:
        return False

    if first.cause is second.cause:
        return True

    first_evidence = decoded_error_evidence(first.cause)

    return (first_evidence is not None) and (first_evidence == decoded_error_evidence(second.cause))


class _ProcessOperation:
    def __init__(self, analysis: _ProcessAnalysis, invocation: Invocation, acknowledged: bool) -> None:
        self.analysis = analysis
        self.invocation = invocation
        self.acknowledged = acknowledged

        self.reference = OperationRef(
            host=analysis.host.identity,
            analysis=analysis.identity,
            operation_id=invocation.operation_id,
        )

        self.remote_observation: Observation | None = None
        self.observation: Observation | None = None
        self.communication_failure: RemoteScienceError | None = None
        self.stop_requested_at: float | None = None
        self.observation_task: asyncio.Task[Observation] | None = None
        self.read_tasks: set[asyncio.Task[bytes]] = set()
        self.release: _ProcessCleanup | None = None
        self.released_result: ResultRef | None = None
        self.detached = False

    def _message(self, action: str, **extra: object) -> dict[str, object]:
        return {"action": action, "analysis": self.analysis.identity, "operation": self.reference.operation_id, **extra}

    def _snapshot(self) -> Observation:
        """Combine scientific facts with already known transport/native evidence.

        The child owns its scientific revision. This handle owns the published
        revision, including later stop, communication and native-retirement facts.
        Reconciliation performs no I/O and never retracts an observed failure.
        """
        host = self.analysis.host
        observed = self.remote_observation

        if observed is None:
            observed = Observation(
                operation=self.reference,
                target=self.invocation.target,
                revision=0,
                acceptance=AcceptanceState.OWNED if self.acknowledged else AcceptanceState.UNCERTAIN,
                dispatch=DispatchState.UNKNOWN,
                finished=False,
                outcome=None,
                result_state=ResultState.NONE,
                result=None,
                states=(),
                progress=(),
                progress_dropped=0,
                failures=(),
                stop_requested=False,
                allowance_expired=False,
                resources=ResourceState.UNKNOWN,
            )

        if (
            (self.communication_failure is None) and
            (not self.detached) and
            (host.channel is not None) and
            (host.channel.failure is not None)
        ):
            self.communication_failure = host._channel_failure(host.channel.failure)

        if self.communication_failure is not None:
            observed = replace(
                observed,
                failures=(*observed.failures, Failure("backend", self.communication_failure)),
                resources=ResourceState.RELEASED
                if observed.resources is ResourceState.RELEASED
                else ResourceState.UNKNOWN,
            )

        exited = host._worker_exited

        if exited:
            # The bytes lived only in this child. Its death proves their loss,
            # not a successful scientific disposer or a particular work outcome.
            observed = replace(
                observed,
                finished=True,
                result_state=ResultState.RELEASED
                if observed.result_state is ResultState.AVAILABLE
                else observed.result_state,
                resources=ResourceState.RELEASED
                if (host.retired or (observed.resources is ResourceState.RELEASED))
                else ResourceState.UNKNOWN,
            )

        if (
            (self.stop_requested_at is not None) and
            (
                (observed.stop_requested_at is None) or (self.stop_requested_at < observed.stop_requested_at)
            )
        ):
            observed = replace(observed, stop_requested=True, stop_requested_at=self.stop_requested_at)

        if self.observation is None:
            self.observation = observed
        elif (
            (replace(observed, revision=self.observation.revision) != self.observation) or
            (
                self.observation.revision < observed.revision
            )
        ):
            self.observation = replace(observed, revision=max(observed.revision, self.observation.revision + 1))

        return self.observation

    def _unavailable(self, cause: BaseException) -> Observation:
        if self.communication_failure is None:
            self.communication_failure = self.analysis.host._channel_failure(cause)

        return self._snapshot()

    def _accept_observation(self, observed: Observation) -> Observation:
        require_type(observed, Observation)

        if not (observed.operation == self.reference):
            raise ValueError(f"{reprlib.repr(observed.operation)=} ≠ {self.reference=}")

        if not (observed.target == self.invocation.target):
            raise ValueError(f"{reprlib.repr(observed.target)=} ≠ {reprlib.repr(self.invocation.target)=}")

        return observed

    async def _peek_remote(self) -> Observation:
        if self.detached or self.analysis.host._worker_exited:
            return self._snapshot()

        observed = await self.analysis.host._exchange_async(
            self._message("observe"),
            accept=self._accept_observation,
        )

        # The original task publishes its evidence even when its caller stopped
        # waiting before the reply arrived.
        return self._publish(observed)

    def _publish(self, observed: Observation) -> Observation:
        if (self.remote_observation is None) or (self.remote_observation.revision <= observed.revision):
            if self.remote_observation is not None:
                # Scientific fields can advance before the child's completion
                # callback increments its revision. Accept those facts, while
                # retaining identical remote failures as their original owners.
                previous_failures = self.remote_observation.failures

                failures = []

                for (index, failure) in enumerate(observed.failures):
                    if (index < len(previous_failures)) and _same_failure_evidence(previous_failures[index], failure):
                        failure = previous_failures[index]

                    failures.append(failure)

                observed = replace(observed, failures=tuple(failures))

            self.remote_observation = observed

        return self._snapshot()

    def _barriers(self) -> tuple[asyncio.Task, ...]:
        return tuple(control.task for control in (self.analysis.cleanup, self.release) if control is not None)

    def _pending(self) -> tuple[asyncio.Task, ...]:
        return (*self.read_tasks, *((self.observation_task,) if self.observation_task is not None else ()))

    async def _observe_remote(self, before: tuple[asyncio.Task, ...]) -> Observation:
        await _join_originals(before)

        try:
            return await self._peek_remote()
        except (RemoteScienceError, LookupError) as cause:
            # Original I/O publishes failure even if its observer left first.
            observed = self._unavailable(cause)

            if not (observed.finished):
                raise self.communication_failure

            return observed

    async def observe(self, *, after: int | None, wait_seconds: float) -> Observation:
        require_running_loop(self.analysis.host.loop)
        require_nonnegative_seconds(wait_seconds)
        current = self._snapshot()

        if after is not None:
            require_type(after, int)

            if not (0 <= after <= current.revision):
                raise ValueError(f"Observation cursor {after=} should be nonnegative and not exceed {current.revision=}")

        if self.communication_failure is not None:
            if current.finished or (wait_seconds == 0):
                return current

            raise self.communication_failure

        if self.detached or self.analysis.host._worker_exited or (current.finished and (wait_seconds == 0)):
            return current

        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds

        while True:
            if (self.observation_task is None) or self.observation_task.done():
                before = self._barriers()
                self.observation_task = _start_owned_task(partial(self._observe_remote, before))

            # Return cached facts when the caller's wait is exhausted. The
            # original remote observation remains owned and will publish later.
            if (wait_seconds == 0) or ((after is not None) and (after != current.revision)):
                return current

            try:
                observed = await asyncio.wait_for(
                    asyncio.shield(self.observation_task),
                    timeout=max(0, deadline - loop.time()),
                )
            except TimeoutError:
                return self._snapshot()

            if (after is None) or (after != observed.revision) or observed.finished or (loop.time() >= deadline):
                return observed

            current = observed

            await asyncio.sleep(min(0.1, max(0, deadline - loop.time())))

    def request_stop(self) -> None:
        require_running_loop(self.analysis.host.loop)

        if self.stop_requested_at is None:
            self.stop_requested_at = self.analysis.host.loop.time()

            if (not self.analysis.closed) and (not self._snapshot().finished):
                self.analysis.host._exchange(self._message("stop_operation"), accept=_acknowledged)

    async def read_result(self, result: ResultRef) -> bytes:
        require_running_loop(self.analysis.host.loop)
        self._require_result(result)

        require_type(self.release, type(None), error_factory=ValueError)

        before = self._barriers()

        async def read() -> bytes:
            await _join_originals(before)

            return await self.analysis.host._exchange_async(
                self._message("read_result", result=result),
                accept=self._accept_result,
            )

        task = _start_owned_task(read)

        self.read_tasks.add(task)
        task.add_done_callback(self.read_tasks.discard)

        return await asyncio.shield(task)

    def _accept_result(self, payload: bytes) -> bytes:
        require_type(payload, bytes)

        if not (len(payload) <= self.invocation.policy.reject_encoded_result_over_bytes):
            raise ValueError(f"{len(payload)=} should not exceed {self.invocation.policy.reject_encoded_result_over_bytes=}")

        return payload

    def _require_result(self, result_ref: ResultRef) -> None:
        require_type(result_ref, ResultRef)

        observed = self._snapshot()

        if not (result_ref.operation == self.reference):
            raise ValueError(f"{reprlib.repr(result_ref.operation)=} ≠ {self.reference=}")

        if not (result_ref == observed.result):
            raise ValueError(f"{reprlib.repr(result_ref)=} ≠ {reprlib.repr(observed.result)=}")

        if not (observed.finished):
            raise ValueError(f"{observed.finished=} should be True before using {reprlib.repr(result_ref)=}")

        if not (observed.result_state is ResultState.AVAILABLE):
            raise ValueError(f"{reprlib.repr(observed.result_state)=} should be {ResultState.AVAILABLE=}")

    def release_result(self, result: ResultRef) -> _ProcessCleanup:
        require_running_loop(self.analysis.host.loop)
        require_type(result, ResultRef)

        if self.release is None:
            self._require_result(result)

            if not (self.analysis.host.retiring is False):
                raise ValueError(f"{self.analysis.host.retiring=} assigns remaining result disposal to the host")

            before = (*self.analysis.host.exchanges, *self._pending(), *self._barriers())
            self.released_result = result

            self.release = _ProcessCleanup(
                self.analysis.host,
                lambda: self._release_remote(result),
                seconds=self.invocation.policy.cleanup_overdue_flag_seconds,
                before=before,
            )
        elif not (self.released_result == result):
            raise ValueError(f"{reprlib.repr(result)=} ≠ {reprlib.repr(self.released_result)=}")

        return self.release

    def _accept_release(self, release_observation):
        require_type(release_observation, dict, error_factory=ValueError)

        if not (set(release_observation) == (expected_release_fields := {"cleanup", "operation"})):
            raise ValueError(f"{reprlib.repr(set(release_observation))=} ≠ {expected_release_fields=}")

        _cleanup_observation(release_observation["cleanup"])
        self._accept_observation(release_observation["operation"])

        return release_observation

    async def _release_remote(self, result_ref: ResultRef) -> CleanupObservation:
        release_observation = await self.analysis.host._exchange_async(
            self._message("release_result", result=result_ref),
            accept=self._accept_release,
        )

        self._publish(release_observation["operation"])

        if release_observation["cleanup"].settled and self.analysis.forgotten:
            self.detached = True

        return release_observation["cleanup"]


class _ProcessAnalysis:
    """Own a reservation and its evidence through close or native retirement.

    Close seals admission and retains one cleanup control joining earlier
    exchanges, reads and releases. Final observations precede forget; warm reuse
    requires its acknowledgement. Native retirement separately ends custody when
    science cannot close. Results remain independently owned by their original
    operations after analysis closure.
    """

    def __init__(self, host: ProcessExecutionHost, *, reporting: ReportingSettings) -> None:
        self.host = host
        self.identity = uuid4().hex
        self.reporting = reporting

        self.reservation_ref = ReservationRef(
            host=host.identity,
            analysis=self.identity,
            allocation=host.hosted.allocation.allocation,
            binding_id=host.hosted.description.binding_id,
            binding_revision=host.hosted.description.binding_revision,
        )

        self.closed = False
        self.forgotten = False
        self.operations: dict[str, _ProcessOperation] = {}
        self.cleanup: _ProcessCleanup | None = None

    def reservation(self, *, allocation: AllocationRef) -> ReservationRef:
        require_running_loop(self.host.loop)

        if not (allocation == self.host.hosted.allocation):
            raise ValueError(f"{reprlib.repr(allocation)=} ≠ {reprlib.repr(self.host.hosted.allocation)=}")

        return self.reservation_ref

    def submit(self, invocation: Invocation) -> _ProcessOperation | NotAdmitted:
        require_running_loop(self.host.loop)
        require_type(invocation, Invocation)

        if self.closed or self.host.retiring:
            return NotAdmitted(AdmissionCode.CLOSED, f"Cannot submit with {self.closed=} or {self.host.retiring=}")

        if invocation.reservation != self.reservation_ref:
            return NotAdmitted(
                AdmissionCode.INVALID_REFERENCE,
                f"{reprlib.repr(invocation.reservation)=} ≠ {self.reservation_ref=}"
            )

        if (invocation.target.binding_id, invocation.target.binding_revision) != (
            self.reservation_ref.binding_id,
            self.reservation_ref.binding_revision,
        ):
            return NotAdmitted(
                AdmissionCode.INVALID_REQUEST,
                f"Binding of {reprlib.repr(invocation.target)=} should match {self.reservation_ref=}",
            )

        existing = self.operations.get(invocation.operation_id)

        if existing is not None:
            if not (existing.invocation == invocation):
                raise RequestConflict(f"{reprlib.repr(invocation.operation_id)=} already identifies another invocation")

            return existing

        if self.host._worker_exited:
            return NotAdmitted(
                AdmissionCode.CLOSED,
                f"{self.host._worker_exited=} prevents admitting {invocation.operation_id=}"
            )

        largest_payload_byte_requirement = max(
            invocation.policy.reject_encoded_input_over_bytes,
            invocation.policy.reject_encoded_result_over_bytes,
            len(invocation.payload),
        )

        if not (largest_payload_byte_requirement <= MAX_PAYLOAD_BYTES):
            return NotAdmitted(
                AdmissionCode.UNSUPPORTED,
                f"{largest_payload_byte_requirement=} should not exceed {MAX_PAYLOAD_BYTES=}"
            )

        request_frame = frame({"action": "submit", "invocation": invocation})
        operation = _ProcessOperation(self, invocation, acknowledged=False)
        self.operations[invocation.operation_id] = operation

        def accept(admission_response):
            if (type(admission_response) is dict) and (set(admission_response) == {"refusal"}):
                require_type(admission_response["refusal"], NotAdmitted)

                return admission_response["refusal"]

            require_type(admission_response, dict, error_factory=ValueError)

            if not (set(admission_response) == (expected_admission_fields := {"operation"})):
                raise ValueError(f"{reprlib.repr(set(admission_response))=} ≠ {expected_admission_fields=}")

            if not (admission_response["operation"] == operation.reference):
                raise ValueError(f"{reprlib.repr(admission_response['operation'])=} ≠ {operation.reference=}")

            return operation

        try:
            admitted_operation = self.host._exchange_frame(request_frame, accept=accept)
        except StartDeadlineExpired:
            # The worker raises this SDK outcome before creating an operation.
            # A received refusal proves non-admission; transport loss does not.
            del self.operations[invocation.operation_id]

            raise
        except BaseException as cause:
            operation.communication_failure = self.host._channel_failure(cause)

            if not isinstance(cause, Exception):
                raise
        else:
            if isinstance(admitted_operation, NotAdmitted):
                del self.operations[invocation.operation_id]

                return admitted_operation

            operation.acknowledged = True

        return operation

    def request_stop(self) -> None:
        require_running_loop(self.host.loop)

        if not self.closed:
            self.closed = True

            self.host._exchange({"action": "stop_analysis", "analysis": self.identity}, accept=_acknowledged)

    def close(self) -> _ProcessCleanup:
        require_running_loop(self.host.loop)

        if self.cleanup is None:
            self.closed = True

            seconds = min(
                (
                    operation.invocation.policy.cleanup_overdue_flag_seconds
                    for operation in self.operations.values()
                ),
                default=self.host.retirement_seconds,
            )

            before = list(self.host.exchanges)

            for operation in self.operations.values():
                before.extend(operation._pending())

                if operation.release is not None:
                    before.append(operation.release.task)

            self.cleanup = _ProcessCleanup(self.host, self._close_remote, seconds=seconds, before=tuple(before))

        return self.cleanup

    async def _close_remote(self) -> CleanupObservation:
        observed = await self.host._exchange_async(
            {"action": "close_analysis", "analysis": self.identity},
            accept=_cleanup_observation,
        )

        if (not observed.settled) or observed.failures:
            return observed

        # Each reply is independently bounded. New public reads/releases wait
        # for this original task; earlier ones were joined before close began.
        for operation in self.operations.values():
            await operation._peek_remote()

        await self.host._exchange_async(
            {"action": "forget_analysis", "analysis": self.identity},
            accept=_acknowledged,
        )

        self.forgotten = True

        for operation in self.operations.values():
            operation.detached = (operation._snapshot().result_state is not ResultState.AVAILABLE)

        self.host._release_analysis(self)

        return observed
