"""Serialize typed calls within one process-host analysis."""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from provider_core.contribution import CallBinding, NoInput, ref
from provider_core.contribution_errors import CallRejected
from provider_core.diagnostic_reporting import ReportingSettings

from provider_core.hosting import (
    AdmissionCode,
    CleanupObservation,
    Invocation,
    NotAdmitted,
    Observation,
    OperationPolicy,
    ResultConsumption,
    StartDeadlineExpired,
    _start_owned_task,
)

from provider_core.process_host import ProcessExecutionHost, ProcessSourceWorkspace
from provider_core.scientific import HostedContribution
from provider_core.scientific_call import AdmissionRejected
from provider_core.state_slots import state_references
from provider_core.submission import Submission
from provider_core.type_requirements import require_type


@dataclass(slots=True)
class _Call:
    invocation: Invocation
    binding: CallBinding
    submission: Submission | None = None
    task: asyncio.Task | None = None
    observation: Observation | None = None
    consumption: ResultConsumption | None = None
    failure_reported: bool = False

    def released_successfully(self) -> bool:
        """Use the exact call and release owners to authorize the next call."""

        if (self.task is None) or (not self.task.done()) or self.task.cancelled():
            return False

        if self.task.exception() is not None:
            return False

        return (self.consumption is not None) and (self.consumption.release is not None)


class AnalysisCalls:
    """Keep one process-host analysis open across serial, result-releasing calls.

    The host and hosted contribution remain externally owned. This object owns
    the single analysis and closes it without retiring a settled warm host. Call
    methods cannot exchange state handles in this first shared composition.
    Supplied reporting settings are retained unchanged for that analysis;
    omission loads the host's current settings once when the analysis opens.
    """

    def __init__(
        self,
        *,
        host: ProcessExecutionHost,
        contribution: HostedContribution,
        operation_policy: OperationPolicy,
        reporting: ReportingSettings | None = None,
    ) -> None:
        require_type(host, ProcessExecutionHost)
        require_type(contribution, HostedContribution)
        require_type(operation_policy, OperationPolicy)

        self.host = host
        self.contribution = contribution
        self.operation_policy = operation_policy

        self._analysis = host.open_analysis(
            allocations=frozenset({contribution.allocation}),
            retain_results=False,
            reporting=reporting,
        )

        self._serial = asyncio.Lock()
        self._closed = False
        self._last: _Call | None = None
        self._retirement: asyncio.Task[CleanupObservation] | None = None
        self._worker_retirement: asyncio.Task[CleanupObservation] | None = None

    def source_workspace(self, *, expires_at: float) -> ProcessSourceWorkspace:
        """Retain native source custody under this original analysis."""

        if not (self._closed is False):
            raise AdmissionRejected(NotAdmitted(AdmissionCode.CLOSED, "AnalysisCalls is closed"))

        return self.host.source_workspace(analysis=self._analysis, expires_at=expires_at)

    @property
    def last_failure(self) -> BaseException | None:
        """Return the latest original error, including one whose waiter canceled."""
        call = self._last

        if (call is None) or (call.task is None) or (not call.task.done()) or call.task.cancelled():
            return None

        return call.task.exception()

    @property
    def unreported_failure(self) -> BaseException | None:
        """Return a completed call error only if its waiter never received it."""
        call = self._last

        if (
            (call is None) or
            call.failure_reported or
            (call.task is None) or
            (not call.task.done()) or
            call.task.cancelled()
        ):
            return None

        return call.task.exception()

    @property
    def last_call_start_deadline_expired(self) -> bool:
        """Whether the original backend confirms calculation missed its start window."""
        call = self._last

        if (
            (call is None) or
            (call.submission is None) or
            (call.task is None) or
            (not call.task.done()) or
            call.task.cancelled()
        ):
            return False

        if not isinstance(call.task.exception(), StartDeadlineExpired):
            return False

        return (call.observation is None) or (call.observation.start_deadline_expired)

    # silent-defaults: allow-contract -- NoInput explicitly represents an absent payload; the call codec decides whether absence is valid.
    async def invoke[InputT, OutputT](
        self,
        *,
        method: Callable[..., OutputT],
        scientific_input: InputT | NoInput = NoInput(),
        require_execution: Callable[[], None] | None = None,
        start_not_after: float | None = None,
    ) -> OutputT:
        """Run one call; reuse requires no submission or an observed recoverable outcome."""

        # repo-check: allow-literal-guard-error -- A closed analysis cannot admit another scientific call
        if not (self._closed is False):
            raise AdmissionRejected(NotAdmitted(AdmissionCode.CLOSED, "AnalysisCalls is closed"))

        binding = self.contribution.call(method=method)

        # repo-check: allow-literal-guard-error -- State-port methods are outside this helper's stateless-call contract
        if (binding.description.state_inputs != ()) or (binding.description.state_outputs != ()):
            raise ValueError("AnalysisCalls does not admit methods with state ports")

        invocation = Invocation(
            target=ref(call=binding),
            payload=binding.encode_input(value=scientific_input),
            states=state_references(states={}),
            reservation=self._analysis.reservation(allocation=self.contribution.allocation),
            policy=self.operation_policy,
            start_not_after=start_not_after,
        )

        # Cancellation while queued has no scientific effect and must not leave
        # a detached task that can submit later.

        await self._serial.acquire()
        task_started = False

        try:
            # repo-check: allow-literal-guard-error -- A closed analysis cannot admit another scientific call
            if not (self._closed is False):
                raise AdmissionRejected(NotAdmitted(AdmissionCode.CLOSED, "AnalysisCalls is closed"))

            previous = self._last

            if (
                (previous is not None) and
                (
                    not ((previous.released_successfully()) or (self._permits_next_call(previous)))
                )
            ):
                failure = self.last_failure

                if failure is not None:
                    # A canceled observer can re-enter once to receive the
                    # original failure. Only then can a confirmed rejection
                    # authorize a corrected call.
                    previous.failure_reported = True

                    raise failure

                # repo-check: allow-literal-guard-error -- Neither retained result release nor a confirmed input rejection permits another call
                raise RuntimeError("The prior scientific call did not establish a released result or input rejection")

            call = _Call(invocation=invocation, binding=binding)

            task = _start_owned_task(
                lambda: self._run_call(call=call, require_execution=require_execution),
            )

            call.task = task
            task_started = True
            self._last = call

            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                raise
            except BaseException:
                call.failure_reported = True

                raise
            finally:
                if task.done():
                    self._serial.release()
                else:
                    # The owned call remains the only operation on this analysis.
                    task.add_done_callback(lambda _done: self._serial.release())
        finally:
            if not task_started:
                self._serial.release()

    async def _run_call[OutputT](
        self,
        *,
        call: _Call,
        require_execution: Callable[[], None] | None,
    ) -> OutputT:
        # repo-check: allow-literal-guard-error -- Closing seals queued work before its final submission guard
        if not (self._closed is False):
            raise AdmissionRejected(NotAdmitted(AdmissionCode.CLOSED, "AnalysisCalls closed before scientific submission"))

        if require_execution is not None:
            require_execution()

        # No await may separate the final capability check from admission.
        # repo-check: allow-literal-guard-error -- Closing seals queued work before its final submission guard
        if not (self._closed is False):
            raise AdmissionRejected(NotAdmitted(AdmissionCode.CLOSED, "AnalysisCalls closed before scientific submission"))

        # Keep the invocation but create its submit owner only after the
        # last synchronous admission guard. Its absence is evidence that this
        # original task could not have submitted work.
        submission = Submission(analysis_executor=self._analysis, invocation=call.invocation)

        call.submission = submission
        admission = submission.submit()

        # repo-check: retain-type-guard -- Dispatch the original submission outcome; a type-rejection helper would lose the owned non-admission refusal.
        if isinstance(admission, NotAdmitted):
            raise AdmissionRejected(admission)

        observation = await submission.wait()
        call.observation = observation
        result = observation.require_result()
        decoded: list[OutputT] = []

        async def decode(payload: bytes) -> None:
            decoded.append(cast(OutputT, call.binding.result_codec.decode(payload)))

        consumption = ResultConsumption(operation=admission, result=result, receive=decode)
        call.consumption = consumption

        await consumption.consume()

        return decoded[0]

    @staticmethod
    def _permits_next_call(call: _Call) -> bool:
        if (call.task is None) or (not call.task.done()) or call.task.cancelled():
            return False

        failure = call.task.exception()

        if not call.failure_reported:
            return False

        if call.submission is None:
            return True

        if isinstance(failure, StartDeadlineExpired):
            if call.observation is None:
                # The backend reports this exact outcome only when it confirms
                # that the original invocation did not start. A missing
                # Submission.operation alone is not evidence of that.
                return True

            return call.observation.start_deadline_expired

        if (call.observation is None) or (not isinstance(failure, CallRejected)):
            return False

        return any(
            ((observed.phase == "calculation") and (observed.cause is failure))
            for observed in call.observation.failures
        )

    @staticmethod
    def _requires_worker_retirement(call: _Call | None) -> bool:
        if (call is None) or (call.observation is None):
            return False

        return any(
            ((failure.phase == "calculation") and (not isinstance(failure.cause, CallRejected)))
            for failure in call.observation.failures
        )

    def _start_reader_retirement(self, *, deadline: float) -> asyncio.Task[CleanupObservation]:
        if (self._retirement is None) or self._cleanup_attempt_failed(self._retirement):
            self._retirement = _start_owned_task(
                lambda: self.host.retire_readers(analysis=self._analysis, deadline=deadline),
            )

        return self._retirement

    def _start_worker_retirement(self, *, deadline: float) -> asyncio.Task[CleanupObservation]:
        if (self._worker_retirement is None) or self._cleanup_attempt_failed(self._worker_retirement):
            self._worker_retirement = _start_owned_task(
                lambda: self.host.retire_worker(deadline=deadline),
            )

        return self._worker_retirement

    @staticmethod
    def _cleanup_attempt_failed(task: asyncio.Task[CleanupObservation]) -> bool:
        return task.done() and (task.cancelled() or (task.exception() is not None))

    async def close(self, *, deadline: float) -> CleanupObservation:
        """Seal once, retire readers by the caller deadline, then join the call."""
        self._closed = True

        if self._requires_worker_retirement(self._last):
            retirement = self._start_worker_retirement(deadline=deadline)
        else:
            retirement = self._start_reader_retirement(deadline=deadline)

        # Native retirement starts before joining the serial call. Historical
        # call/codec errors remain available through last_failure; they do not
        # invalidate a settled reader-retirement receipt.
        observation = await asyncio.shield(retirement)

        if self._last is not None:
            task = self._last.task

            if task is not None:
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    current = asyncio.current_task()

                    if (current is not None) and current.cancelling():
                        raise

                    if not task.cancelled():
                        raise
                # The original task retains call errors; only a settled
                # reader-retirement receipt permits source-file removal.
                except BaseException:
                    pass

        # A calculation may finish with a source-reader error while graceful
        # analysis closure is already in progress. Do not return its settled
        # warm-worker receipt as proof that an uncertain worker-local fd closed.
        if (self._requires_worker_retirement(self._last)) and (not self.host.retired):
            worker_retirement = self._start_worker_retirement(deadline=deadline)
            observation = await asyncio.shield(worker_retirement)

        return observation
