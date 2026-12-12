"""Own one installed scientific process through its native runner session.

The host orchestrates startup and retirement. Channel exchange, analysis evidence
and source-file clients retain their own original actions; losing a waiter never
grants permission to repeat scientific work.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import reprlib
import time
from types import TracebackType
from typing import Self
from uuid import uuid4

from provider_core._embedded_support import EMBEDDED_CAPABILITIES, _require_supported_binding
from provider_core._process_analysis import _ProcessAnalysis
from provider_core._process_channel import _Channel
from provider_core._process_cleanup import _ProcessCleanup, _cleanup_observation, _join_originals
from provider_core._process_source import ProcessSourceFileWriter as ProcessSourceFileWriter
from provider_core._process_source import ProcessSourceWorkspace as ProcessSourceWorkspace
from provider_core.async_runner_session import AsyncRunnerSession, await_original
from provider_core.contribution import ResourceRequirement
from provider_core.diagnostic_reporting import ReportingSettings

from provider_core.hosting import (
    AllocationRef,
    AnalysisExecution,
    CapacityUnavailable,
    CleanupObservation,
    Failure,
    InstanceRetirement,
    _raise_context_failure,
    _require_positive_capacity,
    _start_owned_task,
    settle_cleanup,
)

from provider_core.policy_defaults import policy_default
from provider_core.process_wire import RemoteScienceError, frame

from provider_core.runner_session import (
    OriginalWorkerExit,
    RunnerSession,
    RunnerStartupStopped,
    RunnerStartupUnavailable,
)

from provider_core.scientific import Contribution, HostedContribution

from provider_core.tools import require_positive_number, require_running_loop
from provider_core.time_limits import require_nonnegative_seconds, require_positive_seconds

from provider_core.type_requirements import require_type


class ProcessExecutionHost:
    """Own science through one deployment-supplied native runner session.

    Deployment starts the existing runner with a fixed installed worker command
    and owner-session lifetime. This host owns its fresh session from construction;
    the native runner owns child termination, reaping and scratch cleanup.
    Load settings at worker startup and again when each analysis starts. Each
    analysis keeps its copy, even if the configuration changes while it runs.

    Analysis/result controls own their cleanup actions; ``cleanups`` retains
    their tasks until completion so host shutdown can join them. Shutdown seals
    the active analysis, joins earlier controls, then asks science to retire.
    Those phases share one scientific grace interval. AsyncRunnerSession owns
    the separate original native allowance and the runner's stop/reap/scratch
    proof; scientific failure cannot renew that allowance or negate a receipt.
    """

    # The child executes through the embedded host and uses its admission rules.
    capabilities = EMBEDDED_CAPABILITIES

    def __init__(
        self,
        *,
        session: RunnerSession,
        input_bytes: int,
        result_bytes: int,
        state_values: int,
        progress_records: int,
        initialization_seconds: float,
        retirement_seconds: float,
        control_exchange_seconds: float = policy_default("process_host", "control_exchange_seconds"),
        load_reporting: Callable[[], ReportingSettings] | None = None,
    ) -> None:
        self.load_reporting = ReportingSettings.load if load_reporting is None else load_reporting

        for (capacity_name, capacity) in (
            ("input_bytes", input_bytes),
            ("result_bytes", result_bytes),
            ("state_values", state_values),
            ("progress_records", progress_records),
        ):
            _require_positive_capacity(capacity, name=capacity_name)

        require_positive_seconds(initialization_seconds)
        require_positive_seconds(retirement_seconds)
        require_positive_seconds(control_exchange_seconds)

        require_type(session, RunnerSession)

        if not (session._connect_started is False):
            raise ValueError(f"{session._connect_started=} should be False before hosting science")

        self.host_options = {
            "input_bytes": input_bytes,
            "result_bytes": result_bytes,
            "state_values": state_values,
            "progress_records": progress_records,
            "initialization_seconds": initialization_seconds,
            "retirement_seconds": retirement_seconds,
        }

        self.initialization_seconds = initialization_seconds
        self.retirement_seconds = retirement_seconds
        self.control_exchange_seconds = control_exchange_seconds
        self.loop = asyncio.get_running_loop()
        self.session = session
        self.native: AsyncRunnerSession | None = None
        self.channel: _Channel | None = None
        self.process_id: int | None = None
        self.start_task: asyncio.Task[HostedContribution] | None = None
        self.start_failure_observed = False
        self.hosted: HostedContribution | None = None
        self.active_analysis: _ProcessAnalysis | None = None
        self.source_cache_available = False
        self.source_workspaces: set[ProcessSourceWorkspace] = set()
        self.retirement: _ProcessCleanup | None = None
        self.retiring = False
        self._reader_stop_requested = False
        self.retired = False
        self.draining = False
        self.scientific_retirement: CleanupObservation | None = None
        self.scientific_shutdown_task: asyncio.Task[None] | None = None
        self.cleanups: set[asyncio.Task[None]] = set()
        self.exchanges: set[asyncio.Task[object]] = set()
        self.exchange_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="science-channel")

    async def __aenter__(self) -> Self:
        require_running_loop(self.loop)

        return self

    async def __aexit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            await settle_cleanup(control=self.retire())
        except BaseException as cleanup:
            _raise_context_failure(original=exception, cleanup=cleanup)

    @staticmethod
    def _member_path(member: Callable[..., object]) -> str:
        member_qualname = member.__qualname__

        if not all((marker not in member_qualname) for marker in ("<locals>", "<lambda>")):
            member_qualname = reprlib.repr(member_qualname)

            raise ValueError(
                f"Cannot derive an installed path with {member_qualname=!s}. "
                f"Define a named contribution class or factory at module scope."
            )

        return f"{member.__module__}:{member_qualname}"  # machine-string: The installed-member resolver requires module:qualified_name without expression labels.

    async def start(
        self,
        *,
        contribution_type: type[Contribution],
        constructor: str,
        startup: Mapping[str, object],
        requirements: frozenset[ResourceRequirement],
    ) -> HostedContribution:
        """Create the real model in a persistent child and retain its ownership."""

        require_running_loop(self.loop)

        require_type(self.start_task, type(None), error_factory=RuntimeError)

        if not (not self.retiring):
            raise RuntimeError(f"{self.retiring=} prevents starting another allocation")

        # Compile and validate before connecting: a control connection can
        # acquire a worker even if its greeting or scientific reply is lost.
        contribution_path = self._member_path(contribution_type)

        declaration = HostedContribution(
            contribution=None,
            contribution_type=contribution_type,
            host=uuid4().hex,
            allocation_name=uuid4().hex,
            requirements=requirements,
        )

        _require_supported_binding(declaration)
        require_type(constructor, str)

        (module, separator, member) = constructor.partition(":")

        if not (module and separator and member and ("<locals>" not in member)):
            raise ValueError(f"{reprlib.repr(constructor)=} should name a module:factory without '<locals>'")

        message = {
            "action": "start",
            "reporting": self.load_reporting().as_config(),
            "host_options": self.host_options,
            "constructor": constructor,
            "contribution_type": contribution_path,
            "startup": dict(startup),
            "requirements": tuple(requirements),
        }

        frame(message)
        deadline = time.monotonic() + self.initialization_seconds
        self.native = AsyncRunnerSession(self.session, setup_not_after=deadline)
        self.start_task = _start_owned_task(lambda: self._start_session(message, declaration, deadline))

        try:
            return await asyncio.shield(self.start_task)
        except BaseException as cause:
            if self.start_task.done() and not self.start_task.cancelled() and (self.start_task.exception() is cause):
                self.start_failure_observed = True

            raise

    async def _start_session(
        self,
        message: dict[str, object],
        declaration: HostedContribution,
        deadline: float
    ) -> HostedContribution:
        await self.native.connect(wait_seconds=self.initialization_seconds)
        self.channel = _Channel(self.session.science, exchange_seconds=self.control_exchange_seconds)

        def accept(ready):
            require_type(ready, dict, error_factory=ValueError)

            if not (
                set(ready)
                == (
                    expected_readiness_fields := {
                        "allocation",
                        "binding_revision",
                        "process_id",
                        "source_cache_available",
                    }
                )
            ):
                raise ValueError(f"{reprlib.repr(set(ready))=} ≠ {expected_readiness_fields=}")

            require_type(ready["allocation"], AllocationRef)
            require_type(ready["process_id"], int)
            require_type(ready["source_cache_available"], bool)

            if not (ready["process_id"] > 0):
                raise ValueError(f"{ready['process_id']=} should be positive")

            if not (ready["binding_revision"] == declaration.description.binding_revision):
                raise ValueError(f"{reprlib.repr(ready['binding_revision'])=} ≠ {declaration.description.binding_revision=}")

            return ready

        ready = await self._exchange_async(message, seconds=max(0, deadline - time.monotonic()), accept=accept)
        allocation = ready["allocation"]

        hosted = HostedContribution(
            contribution=None,
            contribution_type=declaration.contribution_type,
            host=allocation.host,
            allocation_name=allocation.allocation,
            requirements=declaration.requirements,
        )

        if not (hosted.allocation == allocation):
            raise RemoteScienceError(f"{reprlib.repr(hosted.allocation)=} ≠ {reprlib.repr(allocation)=}")

        if not (hosted.description.binding_revision == ready["binding_revision"]):
            raise RemoteScienceError(f"{hosted.description.binding_revision=} ≠ {ready['binding_revision']=}")

        self.hosted = hosted
        self.process_id = ready["process_id"]
        self.source_cache_available = ready["source_cache_available"]

        return hosted

    @property
    def identity(self) -> str:
        """Return the hosted allocation's SDK owner identity."""

        return self.hosted.allocation.host

    @property
    def allocations(self) -> frozenset[AllocationRef]:
        """Retain the hosted allocation until its resource retirement is confirmed."""

        return frozenset() if ((self.hosted is None) or self.retired) else frozenset({self.hosted.allocation})

    def _channel_failure(self, cause: BaseException) -> RemoteScienceError:
        if isinstance(cause, RemoteScienceError):
            failure = cause
        else:
            failure = RemoteScienceError("Scientific request has an uncertain outcome; retain its original owner")
            failure.__cause__ = cause

        if self.channel is not None:
            self.channel.fail(failure)

        return failure

    def _exchange_frame(self, request_frame, seconds=None, *, accept=None, deadline=None):
        if not (self.draining is False):
            raise RemoteScienceError(f"{self.draining=}; no request bytes were sent")

        if not (self.channel is not None):
            raise RemoteScienceError(f"{self.channel=} should be connected before sending a scientific request")

        if deadline is None:
            exchange_seconds = (
                self.control_exchange_seconds if seconds is None else require_nonnegative_seconds(seconds)
            )

            deadline = time.monotonic() + exchange_seconds

        return self.channel.exchange_frame(request_frame, deadline=deadline, accept=accept)

    def _exchange(self, message, seconds=None, *, accept=None):
        return self._exchange_frame(frame(message), seconds, accept=accept)

    async def _exchange_async(self, message, seconds=None, *, accept=None):
        require_running_loop(self.loop)

        if not (self.draining is False):
            raise RemoteScienceError(f"{self.draining=}; no request bytes were sent")

        request_frame = frame(message)
        exchange_seconds = self.control_exchange_seconds if seconds is None else require_nonnegative_seconds(seconds)
        deadline = time.monotonic() + exchange_seconds

        async def exchange():
            original = self.exchange_executor.submit(
                self._exchange_frame,
                request_frame,
                accept=accept,
                deadline=deadline,
            )

            return await await_original(original, deadline=None)

        task = _start_owned_task(exchange)

        self.exchanges.add(task)
        task.add_done_callback(self.exchanges.discard)

        return await asyncio.shield(task)

    # silent-defaults: allow-contract -- Ordinary analyses retain result handles after closure; typed calls release them
    def open_analysis(
        self,
        *,
        allocations: frozenset[AllocationRef],
        retain_results: bool = True,
        reporting: ReportingSettings | None = None,
    ) -> AnalysisExecution:
        """Reserve this host's allocation for one analysis.

        Supplied reporting settings are retained unchanged for the analysis;
        omission loads this host's current settings once after admission checks.
        """
        require_running_loop(self.loop)
        require_type(retain_results, bool)

        if not (not self.retiring):
            raise CapacityUnavailable(f"{self.retiring=} prevents opening another analysis")

        if not (self.hosted is not None):
            raise CapacityUnavailable(f"{self.hosted=} should identify a hosted contribution")

        if not (self.active_analysis is None):
            raise CapacityUnavailable(f"Analysis {self.active_analysis.identity=} still occupies this host")

        if not (self.channel is not None):
            raise CapacityUnavailable(f"{self.channel=} should be connected before opening an analysis")

        if not (self.channel.failure is None):
            raise CapacityUnavailable(
                f"Cannot open an analysis after {type(self.channel.failure)=}"
            ) from self.channel.failure

        if not (self.session.retirement is None):
            raise CapacityUnavailable(f"{reprlib.repr(self.session.retirement)=} should be None before opening an analysis")

        if not (self.session.original_exit is None):
            raise CapacityUnavailable(f"{self.session.original_exit=} prevents opening another analysis")

        if not (allocations == (expected_allocations := frozenset({self.hosted.allocation}))):
            raise ValueError(f"{reprlib.repr(allocations)=} ≠ {reprlib.repr(expected_allocations)=}")

        if reporting is None:
            reporting = self.load_reporting()

        require_type(reporting, ReportingSettings)

        analysis = _ProcessAnalysis(self, reporting=reporting)
        self.active_analysis = analysis

        def accept(reservation):
            if not (reservation == analysis.reservation_ref):
                raise ValueError(f"{reprlib.repr(reservation)=} ≠ {analysis.reservation_ref=}")

            return reservation

        try:
            self._exchange(
                {
                    "action": "open_analysis",
                    "analysis": analysis.identity,
                    "retain_results": retain_results,
                    "reporting": analysis.reporting.as_config(),
                },
                accept=accept,
            )
        except BaseException as cause:
            # A possibly acquired remote reservation remains host-owned even
            # though the caller has not received its analysis handle.
            failure = self._channel_failure(cause)

            if not isinstance(cause, Exception):
                raise

            if not (failure is not cause):
                raise

            raise failure from cause

        return analysis

    @property
    def _worker_exited(self) -> bool:
        return (self.session.original_exit is not None) or (self.session.retirement is not None)

    def _release_analysis(self, analysis: _ProcessAnalysis) -> None:
        if self.active_analysis is analysis:
            self.active_analysis = None

    def source_workspace(self, *, analysis: _ProcessAnalysis, expires_at: float) -> ProcessSourceWorkspace:
        """Retain a client before opening its runner-owned source workspace."""

        require_running_loop(self.loop)

        # repo-check: allow-literal-guard-error -- One retained workspace blocks another; its private identifiers add no permission to replace it.
        if not (len(self.source_workspaces) == 0):
            raise CapacityUnavailable("This worker already retains a source workspace")

        return ProcessSourceWorkspace(self, analysis, expires_at=expires_at)

    def retire_allocation(self, reference: AllocationRef) -> InstanceRetirement:
        require_running_loop(self.loop)

        if not (self.hosted is not None):
            raise ValueError(f"{self.hosted=} should identify the allocation being retired")

        if not (reference == self.hosted.allocation):
            raise ValueError(f"{reprlib.repr(reference)=} ≠ {reprlib.repr(self.hosted.allocation)=}")

        return self.retire()

    def retire(self) -> InstanceRetirement:
        require_running_loop(self.loop)

        if self.retirement is None:
            # Graceful scientific shutdown can exit before native stop is needed
            self.session.mark_interruption()

            self.retiring = True
            self.retirement = _ProcessCleanup(self, self._shutdown, seconds=self.retirement_seconds)

        return self.retirement

    async def retire_worker(self, *, deadline: float) -> CleanupObservation:
        """Stop and confirm this process host by the caller's monotonic deadline.

        Unlike retire_readers(), this does not retain a settled warm worker.
        It is for owners that cannot prove a returned operation released every
        worker-local resource, such as a source descriptor whose close failed.
        The existing native retirement remains the sole stop, kill and reap owner.
        """
        require_running_loop(self.loop)
        require_positive_number(deadline)

        if not (time.monotonic() < deadline):
            raise TimeoutError("Worker retirement has no remaining deadline allowance")

        self._reader_stop_requested = True

        retirement = self.retire()

        if self.native is not None:
            try:
                self.native.request_stop()
            # AsyncRunnerSession retains its stop failure; this host joins
            # that same cleanup owner below.
            except BaseException:
                pass

        async with asyncio.timeout_at(deadline):
            await asyncio.shield(retirement.task)

        observation = await retirement.observe(after=None, wait_seconds=0)

        if not (observation.settled):
            causes = [failure.cause for failure in observation.failures]

            if not (causes):
                raise RuntimeError("Worker retirement returned without a settled resource checkpoint")

            # repo-check: allow-literal-guard-error -- The retained native cleanup failures provide the group's evidence
            raise BaseExceptionGroup("Worker retirement remains unconfirmed", causes)

        if not (time.monotonic() < deadline):
            raise TimeoutError("Worker retirement was not confirmed before its deadline")

        return observation

    @property
    def reader_retirement_seconds(self) -> float:
        """Scientific grace plus this session's aggregate native allowance.

        The runner's configured TERM/KILL/reap/scratch envelope must fit its
        native session allowance. A shorter caller deadline cannot enlarge it
        or turn a timeout into evidence that the worker stopped.
        """

        return self.retirement_seconds + self.session.retirement_seconds

    async def retire_readers(self, *, analysis: _ProcessAnalysis, deadline: float) -> CleanupObservation:
        """Seal one owned analysis, retaining the warm worker when it settles.

        Reserve the native allowance before the absolute monotonic deadline.
        If graceful analysis close cannot settle, stop the original worker and
        join its original retirement. Historical failures remain on the cleanup
        controls for the enclosing host reporter; only settled resource facts
        authorize a return here. No work is resubmitted or replayed.
        """
        require_running_loop(self.loop)
        require_positive_number(deadline)
        require_type(analysis, _ProcessAnalysis)

        if analysis.host is not self:
            raise ValueError("Cannot retire readers belonging to another scientific host")

        if time.monotonic() >= deadline:
            raise TimeoutError("Scientific reader retirement has no remaining deadline allowance")

        cleanup = analysis.close()

        grace_deadline = min(
            time.monotonic() + self.retirement_seconds,
            deadline - self.session.retirement_seconds,
        )

        try:
            async with asyncio.timeout_at(grace_deadline):
                await asyncio.shield(cleanup.task)
        except TimeoutError:
            # The original close remains owned. Only the actual checkpoint
            # below, or a reaped native worker, can authorize file deletion.
            pass

        observation = await cleanup.observe(after=None, wait_seconds=0)

        if not observation.settled:
            # Do not spend another scientific grace on fallback. The native
            # owner already retains stop failures and must still be joined.
            observation = await self.retire_worker(deadline=deadline)

        if time.monotonic() >= deadline:
            raise TimeoutError("Scientific readers were not confirmed retired before their deadline")

        return observation

    async def observe_exit(self, *, wait_seconds: float) -> OriginalWorkerExit | None:
        """Observe loss of this original worker without retiring a healthy host.

        Timeout and cancellation affect only this wait. The SDK retains the
        original monitor and its identity-correlated evidence. None denotes a
        final retirement receipt without exit observed before local interruption;
        it establishes neither exit cause nor cleanup authorization. The provider
        maps confirmed loss to its offering policy.
        """
        require_running_loop(self.loop)

        if self.native is None:
            raise RuntimeError(f"{self.native=} should own a started worker before observing exit")

        return await self.native.observe_exit(wait_seconds=wait_seconds)

    async def _close_science(
        self,
        *,
        deadline: float,
        record_failure: Callable[[str, BaseException], None],
    ) -> None:
        """Join original startup and scientific cleanup under one captured grace."""

        try:
            await asyncio.shield(self.start_task)
        except BaseException as cause:
            if not self.start_failure_observed:
                record_failure("initialization", cause)

        if self.channel is None:
            return

        if self.active_analysis is not None:
            control = self.active_analysis.close()

            await asyncio.shield(control.task)

            for failure in control.failures:
                record_failure(failure.phase, failure.cause)

        await _join_originals(tuple(task for task in self.cleanups if task is not self.retirement.task))

        observed = await self._exchange_async(
            {"action": "retire"},
            seconds=max(0, deadline - time.monotonic()),
            accept=_cleanup_observation,
        )

        self.scientific_retirement = observed

        for failure in observed.failures:
            record_failure(failure.phase, failure.cause)

        if not (observed.settled):
            raise RemoteScienceError(f"{observed.settled=} should be True after scientific cleanup")

    def _request_native_stop(self, *, record_failure: Callable[[str, BaseException], None]) -> None:
        """Record stop failure without skipping the original native reader."""

        try:
            self.native.request_stop()
        except BaseException as cause:
            record_failure("native_stop", cause)

    @property
    def _no_native_worker(self) -> bool:
        """Only absent setup or confirmed pre-acquisition refusal proves this."""

        return (
            (self.native.setup is None) or
            (
                (not self.session.control_connected) and
                isinstance(self.native.setup_failure, (RunnerStartupStopped, RunnerStartupUnavailable))
            )
        )

    async def _retire_native(self, *, record_failure: Callable[[str, BaseException], None]) -> None:
        """Attempt native retirement without renewing its original allowance."""

        if (self.scientific_retirement is None) or (not self.scientific_retirement.settled):
            # Stop intent is retained even before connect starts; late setup
            # must not acquire an unowned child.
            self._request_native_stop(record_failure=record_failure)

            if self.channel is not None:
                try:
                    self.channel.interrupt()
                except OSError as cause:
                    record_failure("channel_stop", cause)

        if not self._no_native_worker:
            try:
                if (self.scientific_retirement is not None) and self.scientific_retirement.settled:
                    try:
                        # Leave half of this original native allowance for
                        # stop and join if interpreter exit itself stalls.
                        await self.native.observe_retirement(wait_seconds=self.session.retirement_seconds / 2)
                    except TimeoutError as observation_timeout:
                        self._request_native_stop(record_failure=record_failure)

                        remaining_retirement_seconds = self.native.retirement_deadline - time.monotonic()

                        if not (remaining_retirement_seconds > 0):
                            raise TimeoutError(
                                f"{self.native.retirement_deadline=} expired with {remaining_retirement_seconds=}"
                            ) from observation_timeout

                        await self.native.join_retirement(wait_seconds=remaining_retirement_seconds)
                else:
                    await self.native.observe_retirement(wait_seconds=self.session.retirement_seconds)
            except BaseException as cause:
                record_failure("native_retirement", cause)

                self._request_native_stop(record_failure=record_failure)

    async def _shutdown(self) -> CleanupObservation:
        failures: list[Failure] = []

        def record_failure(phase: str, cause: BaseException) -> None:
            if not any((failure.cause is cause) for failure in failures):
                failures.append(Failure(phase, cause))

        if self.start_task is None:
            self.draining = True

            self.session.close()
            self.exchange_executor.shutdown(wait=True)
            self.retired = True

            return CleanupObservation(revision=0, settled=True, allowance_expired=False, failures=())

        # This is one scientific grace interval across startup, outstanding
        # handoffs and contribution cleanup. An expired wait never cancels the
        # original action. Native stop/join has the runner session's separate,
        # original aggregate allowance; it is never renewed after stop.
        science_deadline = time.monotonic()

        if not self._reader_stop_requested:
            science_deadline += self.retirement_seconds

        self.scientific_shutdown_task = _start_owned_task(
            partial(self._close_science, deadline=science_deadline, record_failure=record_failure),
        )

        try:
            await asyncio.wait_for(
                asyncio.shield(self.scientific_shutdown_task),
                timeout=max(0, science_deadline - time.monotonic()),
            )
        except BaseException as cause:
            record_failure("cleanup", cause)

        self.draining = True

        await self._retire_native(record_failure=record_failure)

        # Both control readers retain their own fixed I/O deadlines. Join their
        # originals, including after caller timeout, before closing their FDs.
        for original in (self.native.setup, self.native.exit_reader, self.native.reader):
            if original is not None:
                try:
                    await await_original(original, deadline=None)
                except BaseException as cause:
                    if (
                        (original is self.native.setup) and
                        self.start_failure_observed and
                        self.start_task.done() and
                        not self.start_task.cancelled() and
                        (self.start_task.exception() is cause)
                    ):
                        continue

                    record_failure("native_retirement", cause)

        if self.native.stop_failure is not None:
            record_failure("native_stop", self.native.stop_failure)

        if self.native.exit_failure is not None:
            record_failure("native_exit_observation", self.native.exit_failure)

        await _join_originals((self.start_task, self.scientific_shutdown_task))
        await _join_originals(tuple(task for task in self.cleanups if task is not self.retirement.task))
        await _join_originals(tuple(self.exchanges))
        self.exchange_executor.shutdown(wait=True)

        if self.session.lifecycle_reconcilable:
            try:
                # The original native allowance has expired, and stop was
                # already requested. Keep only the original control cursor for
                # late resource proof; no science or cleanup action is retried.
                self.session.close_science()

                await self.native.reconcile_retirement()
            except BaseException as cause:
                record_failure("native_reconciliation", cause)

        receipt = self.session.retirement

        # Stop can prove non-acquisition while the retained setup is joining.
        # Classify its terminal evidence, not the earlier pending snapshot.
        self.retired = self._no_native_worker or ((receipt is not None) and receipt.scratch_released)

        if (receipt is not None) and (receipt.returncode != 0):
            record_failure("worker", RemoteScienceError(f"Scientific worker exited with {receipt.returncode=}"))

        if not self.retired:
            record_failure(
                "native_retirement",
                RemoteScienceError("Scientific worker or scratch retirement remains unconfirmed")
            )

        try:
            self.session.close()
        except BaseException as cause:
            self.retired = False

            record_failure("channel_cleanup", cause)

        if self.retired:
            self.active_analysis = None

        # Historical failures are evidence, not a claim that a confirmed-dead
        # worker still occupies its allocation. settle_cleanup reports failures
        # even when this resource settlement is independently confirmed.
        return CleanupObservation(revision=0, settled=self.retired, allowance_expired=False, failures=tuple(failures))
