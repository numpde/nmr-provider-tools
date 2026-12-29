"""Run bounded concurrent API jobs across declared offerings and their original worker hosts.

AttemptController owns START, phase observation, scientific permission and durable
result handoff. This service selects work, announces availability, and keeps those
owners alive through shutdown. Providers supply their scientific AnalysisSession.
"""

from provider_core.container_guard import require_container

require_container()

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
import logging
import json
from random import uniform
import secrets

from provider_core.adapters.nmr.v1.attempt_request import start_body
from provider_core.analysis import AnalysisOutcomeUnresolved, AnalysisSession
from provider_core.api import ProviderAPI, competing_start
from provider_core.api_errors import ApiFailure, ApiRetryWarnings
from provider_core.attempt_record import MAX_EVIDENCE_BYTES, RecoveryScope, StartPending
from provider_core.attempt_shutdown import drain_attempts
from provider_core.controller import AttemptController, ControllerFailed, LiveStartPolicy, StartDeferred, require_start_replays
from provider_core.diagnostics import failure_evidence, failure_evidence_json
from provider_core.diagnostic_reporting import ReportingSettings, admit_diagnostic

from provider_core.execution import (
    ConditionRecovery,
    ExecutionFailed,
    ObservationRecovery,
    require_condition_recovery,
    require_execution_settings,
    require_observation_recovery,
)

from provider_core.delivery_worker import require_delivery_retry_settings
from provider_core.failure_collection import FailureCollector
from provider_core.hello_publisher import HelloPublisher, fixed_hello_retry_policy
from provider_core.hosting import _join_settlement, _start_owned_task
from provider_core.lifetime import ProviderLifetime
from provider_core.ownership import AttemptClaims, LiveAttemptLimits, LiveCapacityFull, require_terminal_allowance
from provider_core.policy_defaults import policy_default
from provider_core.service_admission import ServiceAdmissionSettings, require_admission_capacity, require_maximum_preparations
from provider_core.process_host import ProcessExecutionHost
from provider_core.process_signals import termination_signals
from provider_core.producer_checkpoint import DeliveryAcceptedCheckpoint
from provider_core.tools import require_type
from provider_core.time_limits import require_nonnegative_seconds, require_positive_seconds
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from provider_core.validation.upstream.nmr.v1.paging import require_page_inputs


log = logging.getLogger(__name__)
recovery_log = log.getChild("recovery")


def _operation_reporting(reporting, *, load_reporting, diagnostic_secrets, operation):
    """Capture before effects; a failed source never authorizes default policy."""

    try:
        if reporting is None:
            reporting = load_reporting()

        require_type(reporting, ReportingSettings)

        return reporting
    except Exception as original:
        try:
            diagnostic = failure_evidence_json(
                original,
                secrets=diagnostic_secrets,
                maximum_bytes=MAX_EVIDENCE_BYTES,
                reporting=ReportingSettings.emergency(),
            )

            # diagnostic-flow: allow-eager-diagnostic-log-serialization -- The explicitly marked emergency sink admits PUBLIC facts only and redacts supplied secrets before byte bounding; proof=packages/provider-core/tests/unit/normative/test_service_reporting.py::ServiceReportingTests.test_initial_settings_failure_is_reported_once_without_starting_resources
            log.error(
                "Provider %s reporting settings unavailable; restricted emergency diagnostic=%s",
                operation,
                diagnostic.decode("utf-8"),
            )
        except Exception as output_failure:
            raise ExceptionGroup(
                "Provider reporting settings and emergency output failed",
                [original, output_failure],
            ) from None

        raise


async def serve_provider(
    *,
    lifetime: ProviderLifetime,
    resources,
    new_service,
    diagnostic_secrets,
    load_reporting=None,
    reporting=None,
):
    """Keep provider exclusion through service settlement and resource retirement.

    resources yields the provider's started resources; new_service receives them
    and the stopping event. Resource entry owns partial-startup cleanup. Signals
    request admission stop; they do not cancel resource startup or prove cleanup.
    Startup failures use the shared bounded operator projection, with supplied
    diagnostic_secrets and no Job INPUT grant. The original error propagates.
    Any failure retains exclusion until process exit, as unconfirmed retirement
    must not permit another provider to acquire the same work.

    Capture startup settings before entering resources, or reuse the supplied
    snapshot. Startup reporting never rereads the source. An initial settings
    failure uses an explicitly marked PUBLIC-only emergency report and then
    propagates; it does not start resources under replacement settings.
    """

    if load_reporting is None:
        load_reporting = ReportingSettings.load

    diagnostic_secrets = tuple(diagnostic_secrets)
    stopping = asyncio.Event()

    with termination_signals(stopping.set):
        lifetime.open()

        service = None
        startup_reporting = None

        try:
            startup_reporting = _operation_reporting(
                reporting,
                load_reporting=load_reporting,
                diagnostic_secrets=diagnostic_secrets,
                operation="startup",
            )

            async with resources as started:
                service = new_service(started, stopping=stopping)

                await service.serve()
        except BaseException as original:
            if (
                (service is None) and
                (startup_reporting is not None) and
                not isinstance(original, asyncio.CancelledError)
            ):
                try:
                    diagnostic = failure_evidence_json(
                        original,
                        secrets=diagnostic_secrets,
                        maximum_bytes=MAX_EVIDENCE_BYTES,
                        reporting=startup_reporting,
                    )

                    # diagnostic-flow: allow-eager-diagnostic-log-serialization -- The configured operator categories select visible facts after credential redaction; proof=packages/provider-core/tests/unit/normative/test_provider_service.py::ProviderServiceTests.test_startup_operator_report_honors_restricted_categories_and_redacts_credentials
                    log.error("Provider startup failed; diagnostic=%s", diagnostic.decode("utf-8"))
                except Exception as output_failure:
                    raise BaseExceptionGroup(
                        "Provider startup and diagnostic output failed",
                        [original, output_failure]
                    ) from None

            raise

        lifetime.close()


@dataclass(frozen=True)
class JobServicePolicy:
    """Service polling and drain intervals; Attempt recovery is supplied separately."""

    feed_seconds: float
    hello_seconds: float
    observation_seconds: float
    drain_retry_seconds: float
    settle_seconds: float
    start_window_seconds: float = policy_default("start", "window_seconds")
    start_maximum_replays: int = policy_default("start", "maximum_replays")
    discovery_page_size: int = policy_default("job_service", "discovery_page_size")

    def __post_init__(self):
        """Reject intervals that cannot bound a polling or recovery step."""

        for seconds in (
            self.feed_seconds,
            self.hello_seconds,
            self.observation_seconds,
            self.drain_retry_seconds,
            self.settle_seconds,
            self.start_window_seconds,
        ):
            require_positive_seconds(seconds)

        require_start_replays(self.start_maximum_replays)

        require_page_inputs(limit=self.discovery_page_size, cursor=None)


class HostFailurePolicy(StrEnum):
    """Stop the service or withdraw a host after exit or an unresolved result."""

    STOP = "stop"
    WITHDRAW = "withdraw"


@dataclass(frozen=True)
class JobOffering:
    """Map one public capability to its already-started host and job adapter.

    Several capabilities may share one host/allocation and select different
    scientific methods in their session factories. Startup and host retirement
    belong to the caller's enclosing resource scope.
    """

    announcement: AnalysisOffering
    host: ProcessExecutionHost
    consumer_id: str  # repo-check: allow-identifier-type -- Composition names the recovery lane; RecoveryScope checks its length and characters.
    generation: str
    new_session: Callable[[], AnalysisSession]

    # silent-defaults: allow-contract -- Existing offerings have no offering-specific cooldown; the service-wide gate remains independent.
    pre_start_delay_seconds: Callable[[], float] | None = None

    # silent-defaults: allow-contract -- Without input-specific admission, AttemptController keeps ownership of its normal input read.
    input_pre_start_delay_seconds: Callable[[bytes], float] | None = None

    maximum_terminal_bytes: int = policy_default("job_service", "maximum_terminal_bytes")

    def __post_init__(self):
        require_terminal_allowance(self.maximum_terminal_bytes)

    def ready(self):
        """Sample this offering's cooldown without delaying other offerings."""

        return (
            (self.pre_start_delay_seconds is None) or
            (
                require_nonnegative_seconds(self.pre_start_delay_seconds()) == 0
            )
        )


@dataclass(slots=True)
class _DiscoveryOutage:
    warnings: ApiRetryWarnings = field(default_factory=ApiRetryWarnings)
    diagnostic_ref: str | None = None

    def recovered(self, notice: str, ordinal: int) -> None:
        """Link the latest reported failure for this offering and read operation."""
        recovery_log.info(
            "%s for offering %d (consecutive failures %d) after diagnostic_ref=%s",
            notice,
            ordinal,
            self.warnings.failures,
            self.diagnostic_ref,
        )


class JobService:
    """Admit jobs within shared capacity while retaining every original Attempt.

    Providers finish configuration and model startup before calling serve().
    WITHDRAW preserves healthy hosts after an unavailable worker; it never starts
    replacement workers. Shared unrecoverable API/identity failures stop the
    service. The caller keeps every host alive until service settlement finishes.
    """

    # silent-defaults: allow-contract -- One preparation preserves sequential preparation for existing callers; deployments can explicitly increase this bound.
    def __init__(
        self,
        *,
        provider_ref: str,  # repo-check: allow-identifier-type -- Configured API principal; RecoveryScope checks its syntax before service execution.
        offerings: tuple[JobOffering, ...],
        host_failure_policy: HostFailurePolicy,
        limits: LiveAttemptLimits,
        display_name,
        description,
        policy,
        new_api,
        new_delivery,
        stopping,
        execution_stopping: asyncio.Event,
        allowed_job_states: frozenset[str],
        delivery_retry_initial_seconds: float,
        delivery_retry_max_seconds: float,
        observation_recovery: ObservationRecovery | None,
        condition_recovery: ConditionRecovery | None,
        new_hello_retry_policy: Callable[[ProviderAPI], Callable[[ApiFailure], float]],
        on_hello_accepted: Callable | None,
        pre_start_delay_seconds: Callable[[], float] | None,
        maximum_preparations=policy_default("job_service", "maximum_preparations"),
        diagnostic_secrets=(),
        load_reporting=None,
        reporting=None,
    ):
        """Retain the API clients and forward the supplied Attempt policies.

        Recovery objects retain their callbacks and separate budgets unchanged.
        new_hello_retry_policy receives the actual Hello API; its callback runs
        only after that API's original exchange retires. A fail-fast callback
        raises the received failure rather than returning a delay.

        Capture one service reporting snapshot before constructing API clients,
        or reuse the supplied snapshot. Discovery and shutdown reports use it
        unchanged; each Attempt retains its separately captured settings.
        """

        if not callable(new_hello_retry_policy):
            raise TypeError("Hello retry policy requires a factory bound to its actual API")

        require_type(execution_stopping, asyncio.Event)
        self.execution_stopping = execution_stopping

        require_execution_settings(
            allowed_job_states=allowed_job_states,
            poll_seconds=policy.observation_seconds,
            task_settle_seconds=policy.settle_seconds,
        )

        require_delivery_retry_settings(delivery_retry_initial_seconds, delivery_retry_max_seconds)
        require_observation_recovery(observation_recovery)
        require_condition_recovery(condition_recovery)
        self.allowed_job_states = allowed_job_states
        self.delivery_retry_initial_seconds = delivery_retry_initial_seconds
        self.delivery_retry_max_seconds = delivery_retry_max_seconds
        self.observation_recovery = observation_recovery
        self.condition_recovery = condition_recovery

        require_maximum_preparations(maximum_preparations)

        self.diagnostic_secrets = tuple(diagnostic_secrets)

        self.reporting = _operation_reporting(
            reporting,
            load_reporting=ReportingSettings.load if load_reporting is None else load_reporting,
            diagnostic_secrets=self.diagnostic_secrets,
            operation="service",
        )

        if (pre_start_delay_seconds is not None) and (not callable(pre_start_delay_seconds)):
            raise TypeError("pre_start_delay_seconds must be callable or None")

        self.pre_start_delay_seconds = pre_start_delay_seconds
        self.preparations = asyncio.Semaphore(maximum_preparations)
        self.offerings = tuple(offerings)

        require_type(limits, LiveAttemptLimits)
        require_admission_capacity(limits, (offering.maximum_terminal_bytes for offering in self.offerings))

        kinds = [offering.announcement.analysis_kind_ref for offering in self.offerings]

        if not (kinds and (len(set(kinds)) == len(kinds))):
            raise ValueError(f"Cannot configure the job service: offering references must be nonempty and unique; {kinds=}")

        self.host_failure_policy = HostFailurePolicy(host_failure_policy)
        self.hosts = tuple(dict.fromkeys(offering.host for offering in self.offerings))
        self.unavailable_hosts = {}
        self.cursors = dict.fromkeys(kinds)
        self.policy = policy
        self.new_api = new_api
        self.new_delivery = new_delivery
        self.api = new_api()

        hello_api = new_api()
        hello_retry_policy = new_hello_retry_policy(hello_api)

        if not callable(hello_retry_policy):
            raise TypeError("Hello retry policy factory must return an explicit retry or fail-fast callback")

        self.publisher = HelloPublisher(
            hello_api,
            provider_ref=provider_ref,
            display_name=display_name,
            description=description,
            # repo-check: allow-tuple-generator -- Hello compares immutable complete snapshots across asynchronous publications.
            offerings=lambda: tuple(
                offering.announcement
                for offering in self.available_offerings
            ),
            stopping=stopping,
            retry_policy=hello_retry_policy,
            on_accepted=on_hello_accepted,
        )

        self.scopes = {
            offering.announcement.analysis_kind_ref: RecoveryScope(
                self.api.origin,
                provider_ref,
                offering.consumer_id,
                offering.generation,
            )
            for offering in self.offerings
        }

        self.stopping = stopping
        self.claims = AttemptClaims.live(limits=limits)
        self._held_controllers = set()
        self.admitting = None

    async def serve(self) -> None:
        """Announce loaded science, consume jobs, then settle every acquired owner."""
        failures = FailureCollector(message="Provider service and shutdown failed")

        # Startup runs separately so the TaskGroup cannot wrap a lone startup failure.
        announcement = None

        with failures.capture():
            if not self.stopping.is_set():
                # Exclude already lost workers from the first snapshot.
                await asyncio.gather(*(self.observe_worker(host) for host in self.hosts))

                announcement = await self.publisher.refresh()

        withdrawal = None

        with failures.capture():
            async with asyncio.TaskGroup() as tasks:
                try:
                    if (announcement is not None) and (not self.stopping.is_set()):
                        tasks.create_task(self.jobs())

                        for host in self.hosts:
                            tasks.create_task(self.watch_worker(host))

                        await self.publisher.run(
                            refresh_seconds=self.policy.hello_seconds,
                            poll_seconds=self.policy.feed_seconds,
                        )
                finally:
                    self.stopping.set()

                    # Start before the group waits for delivery. An independent task
                    # keeps a failed withdrawal from cancelling admitted Jobs.
                    if self.publisher.withdrawal_required:
                        withdrawal = _start_owned_task(self.publisher.withdraw)

        # Let the group consume its own cancellation from a failing child first.
        # Otherwise the protected join reports it as a caller interruption.
        if withdrawal is not None:
            with failures.capture():
                await _join_settlement(task=withdrawal)

        controllers = dict.fromkeys(self.claims.live_owners())

        if self.admitting is not None:
            controllers[self.admitting] = None

        with failures.capture():
            await drain_attempts(
                controllers,
                retry_seconds=self.policy.drain_retry_seconds,
                report_failure=self.report_failure,
            )

        with failures.capture():
            await self.api.retire(owner=self)

        with failures.capture():
            await self.publisher.retire()

        failures.raise_if_any()

    def report_failure(self, cause):
        """Report retained causes; drain_attempts also retains any reporting failure."""

        # todo: Review endpoint diagnostic disclosure and log retention; redaction
        # removes supplied secrets and credential fields, not every private value.
        diagnostic = failure_evidence(cause, secrets=self.diagnostic_secrets, reporting=self.reporting)

        # diagnostic-flow: allow-eager-diagnostic-log-serialization -- This operator sink encodes the already bounded and secret-redacted evidence graph; proof=packages/provider-core/tests/unit/normative/test_job_service.py::JobServiceTests.test_shutdown_report_preserves_redacted_original_failure_graph
        log.error(f"Provider operation failed; diagnostic={json.dumps(diagnostic, ensure_ascii=True)}")

    @property
    def available_offerings(self):
        """Only announce working hosts with room for at least one possible input."""

        # repo-check: allow-tuple-generator -- One immutable inventory is traversed across awaits while host monitors may change availability.
        return tuple(offering for offering in self.offerings if self._available(offering))

    def _available(self, offering: JobOffering) -> bool:
        return (offering.host not in self.unavailable_hosts) and (self._held_capacity_problem(offering) is None)

    def _held_capacity_problem(self, offering: JobOffering, *, input_bytes: int = 1) -> str | None:
        """Check the smallest legal input for a feed, or a particular Job's size."""

        if not self._held_controllers:
            return None

        return self.claims.capacity_problem(
            held_owners=self._held_controllers,
            terminal_bytes=offering.maximum_terminal_bytes,
            input_bytes=input_bytes,
        )

    async def jobs(self):
        """Keep join observers bounded by claims already committed by start()."""

        async with asyncio.TaskGroup() as attempts:
            await self._discover(attempts)

    def _discovery_backoff(self, failure: ApiFailure, outage: _DiscoveryOutage, *, ordinal: int, notice: str) -> float:
        """Report only admitted evidence and respect the shared API retry floor."""
        seconds = self.policy.feed_seconds
        minimum = failure.retry_after_seconds

        if minimum is not None:
            seconds = max(seconds, minimum)

        if not outage.warnings.record(failure, retry_after_seconds=minimum):
            return seconds

        reporting = self.reporting
        (captured, _) = admit_diagnostic(failure, reporting=reporting, diagnostic_secrets=self.diagnostic_secrets)
        diagnostic = failure_evidence(captured, secrets=self.diagnostic_secrets, reporting=reporting)

        # diagnostic-flow: allow-eager-diagnostic-log-serialization -- Project once at the operator sink after removing foreign prose and configured secrets; proof=packages/provider-core/tests/unit/normative/test_job_service.py::JobServiceTests.test_discovery_warning_keeps_status_and_cause_without_source_or_secret_echo
        recovery_log.warning(
            "%s for offering %d (consecutive failures %d). "
            "All feeds pause for at least %s seconds. diagnostic=%s",
            notice,
            ordinal,
            outage.warnings.failures,
            seconds,
            json.dumps(diagnostic, ensure_ascii=True),
        )

        outage.diagnostic_ref = captured.occurrence

        return seconds

    async def _pause_discovery(self, minimum: float) -> bool:
        """Spread polls and retries without shortening the feed or server delay."""
        return await self.pause(minimum + uniform(0, self.policy.feed_seconds / 5))

    async def _discover(self, attempts):
        """Poll each available offering; a shared API backoff pauses all discovery."""

        # Correlate each feed with its latest warning, without retaining any
        # exception, remote text or cursor in the log. Declaration order is
        # stable even when a scientific host withdraws.
        pending_recovery = defaultdict(_DiscoveryOutage)
        input_outages = defaultdict(_DiscoveryOutage)

        while await self._wait_for_pre_start_admission():
            readiness_blocked = False
            waited_for_retry = False

            for ordinal, offering in enumerate(self.offerings, start=1):
                if self.stopping.is_set():
                    return

                if not self._available(offering):
                    continue

                if not offering.ready():
                    readiness_blocked = True

                    continue

                kind = offering.announcement.analysis_kind_ref
                scope = self.scopes[kind]

                try:
                    page = await self.api.jobs(
                        analysis_kind_ref=kind,
                        has_provider_execution_attempt=False,
                        limit=self.policy.discovery_page_size,
                        cursor=self.cursors[kind],
                        owner=self,
                    )
                except ApiFailure as error:
                    await self.api.retire(owner=self)

                    if not self.api.can_retry_job_discovery(error):
                        raise

                    seconds = self._discovery_backoff(
                        error, pending_recovery[kind], ordinal=ordinal, notice="Job discovery will retry",
                    )

                    if (await self._pause_discovery(seconds)) or (not await self._wait_for_pre_start_admission()):
                        return

                    # The shared delay has elapsed. Leave this cursor intact
                    # and let the next offering use the next available read.
                    waited_for_retry = True

                    continue

                if kind in pending_recovery:
                    pending_recovery.pop(kind).recovered("Job discovery recovered", ordinal)

                for job in page.jobs:
                    if self.stopping.is_set():
                        return

                    if not self._available(offering):
                        break

                    feed = job.input

                    if self.claims.owns_job(scope, feed.job_ref):
                        continue

                    verified_input = None
                    input_delay = offering.input_pre_start_delay_seconds

                    # Capacity waits and input reads yield. Recheck admission
                    # against the same feed entry before every possible START.
                    while True:
                        if not await self._wait_for_pre_start_admission():
                            return

                        if (not self._available(offering)) or self.claims.owns_job(scope, feed.job_ref):
                            break

                        if not offering.ready():
                            readiness_blocked = True
                            break

                        try:
                            self.claims.require_capacity(
                                terminal_bytes=offering.maximum_terminal_bytes,
                                input_bytes=feed.input_byte_length,
                            )
                        except LiveCapacityFull:
                            verified_input = None

                            if not self.claims.live_owners():
                                raise

                            if self._held_capacity_problem(offering, input_bytes=feed.input_byte_length) is not None:
                                readiness_blocked = True
                                break

                            if await self.pause(self.policy.feed_seconds):
                                return

                            continue

                        if (input_delay is not None) and (verified_input is None):
                            (verified_input, seconds) = await self._read_selected_input(
                                feed, kind=kind, ordinal=ordinal, outages=input_outages,
                            )

                            if verified_input is not None:
                                continue

                            if seconds is not None:
                                if await self._pause_discovery(seconds):
                                    return

                                waited_for_retry = True

                            break

                        if input_delay is not None:
                            if require_nonnegative_seconds(input_delay(verified_input.specification_bytes)) > 0:
                                readiness_blocked = True
                                break

                        await self.start_job(offering, feed, attempts, preverified_input=verified_input)
                        break

                    verified_input = None

                if self._available(offering):
                    self.cursors[kind] = page.next_cursor

            # Deferred Jobs stay unattempted in the feed. Finish scanning later
            # pages, then the normal cursor wrap revisits them without a cache.
            if not waited_for_retry and (readiness_blocked or not any(self.cursors.values())):
                await self._pause_discovery(self.policy.feed_seconds)

    async def _wait_for_pre_start_admission(self):
        """Wait out a consumer-owned cooldown while SDK owns timing and stop."""

        while not self.stopping.is_set():
            # silent-defaults: allow-contract -- An explicit None means no consumer cooldown is configured; no caller policy value is inferred.
            delay = (
                0.0
                if self.pre_start_delay_seconds is None
                else require_nonnegative_seconds(self.pre_start_delay_seconds())
            )

            if delay == 0:
                return not self.stopping.is_set()

            if await self.pause(delay):
                return False

        return False

    async def _read_selected_input(self, feed, *, kind, ordinal, outages):
        """Return verified input or a deferral with any required shared pause."""

        try:
            verified = await self.api.job_input(feed, analysis_kind_ref=kind, owner=self)
        except ApiFailure as failure:
            await self.api.retire(owner=self)

            if self.api.job_input_is_unavailable(failure, feed=feed, analysis_kind_ref=kind):
                return (None, None)

            if not self.api.can_retry_job_input(failure, feed=feed, analysis_kind_ref=kind):
                raise

            seconds = self._discovery_backoff(
                failure, outages[kind], ordinal=ordinal, notice="Job input deferred until the next feed scan",
            )

            return (None, seconds)

        if kind in outages:
            # The successful read may belong to a different Job.
            outages.pop(kind).recovered("One Job input read succeeded", ordinal)

        return (verified, None)

    # silent-defaults: allow-contract -- Only input-specific readiness supplies an already verified read; ordinary Attempts read their own input.
    async def start_job(self, offering, job_input, attempts, *, preverified_input=None):
        """The SDK confirms START before invoking this session's inference call."""

        kind = offering.announcement.analysis_kind_ref
        scope = self.scopes[kind]

        pending = StartPending(
            scope,
            kind,
            job_input,
            start_body(job_input.job_ref, scope.consumer_id + ":" + secrets.token_hex(32)),
        )

        self.admitting = AttemptController.live(
            self.new_api(),
            self.claims,
            offering.new_session(),
            scope=scope,
            preverified_input=preverified_input,
            stopping=self.execution_stopping,
            admission_stopping=self.stopping,
            start_policy=LiveStartPolicy(
                self.policy.feed_seconds,
                self.retry_notice,
                self.recovery_notice,
                maximum_replays=self.policy.start_maximum_replays,
                window_seconds=self.policy.start_window_seconds,
            ),
            maximum_terminal_bytes=offering.maximum_terminal_bytes,
            preparation_slots=self.preparations,
            diagnostic_secrets=self.diagnostic_secrets,
            preparation_failure_reporting=self.reporting,
            delivery=self.new_delivery(),
            on_delivery_retry=self.retry_notice,
            delivery_retry_initial_seconds=self.delivery_retry_initial_seconds,
            delivery_retry_max_seconds=self.delivery_retry_max_seconds,
            allowed_job_states=self.allowed_job_states,
            poll_seconds=self.policy.observation_seconds,
            task_settle_seconds=self.policy.settle_seconds,
            observation_recovery=self.observation_recovery,
            condition_recovery=self.condition_recovery,
            on_unconfirmed_phase_progress=(
                self.unconfirmed_phase_notice if self.observation_recovery is not None else None
            ),
        )

        log.info(f"Selected {job_input.job_ref=}")

        # Successful start reserves the claim and driver without yielding.
        # Retain the provisional owner until then, including failed admission cleanup.
        controller = self.admitting

        await controller.start(pending)
        self.admitting = None

        attempts.create_task(self.finish_job(offering, pending, controller))

    async def finish_job(self, offering, pending, controller):
        """Observe one retained driver; cancelling this waiter never drops it."""
        job_input = pending.input

        try:
            outcome = await controller.join()
        except ControllerFailed as error:
            if (
                (self.host_failure_policy is HostFailurePolicy.WITHDRAW) and
                (type(error.cause) is ExecutionFailed) and
                (type(error.cause.cause) is AnalysisOutcomeUnresolved)
            ):
                controller.require_held_failure(pending, error)
                self._held_controllers.add(controller)
                self.withdraw_host(offering.host, error)

                if not self.stopping.is_set():
                    recovery_log.warning(
                        "Scientific completion is unknown. The worker was withdrawn and its Attempt remains held. "
                        "Jobs that exceed the remaining capacity will stay unattempted."
                    )
            else:
                match await controller.settle_revocation(error):
                    case None:
                        raise

                log.info(f"Attempt revoked before a result was selected; {job_input.job_ref=}")
        else:
            match outcome:
                case StartDeferred(may_have_committed=False, failure=ApiFailure() as failure) if competing_start(failure):
                    log.info("Skipped automatic START because this provider already attempted job_ref=%r", job_input.job_ref)
                case StartDeferred(failure=ApiFailure() as failure):
                    raise RuntimeError(
                        f"START did not reach a confirmed admission; {job_input.job_ref=}, {outcome.may_have_committed=}"
                    ) from failure
                case DeliveryAcceptedCheckpoint():
                    log.info(f"Result accepted by shared delivery; {job_input.job_ref=}")
                case _:
                    raise RuntimeError(f"Attempt did not reach durable delivery; {job_input.job_ref=}, {type(outcome)=}")

    @property
    def shutdown_ready(self):
        """Keep lifetime exclusion until Attempts, exchanges and withdrawal settle."""

        return (
            ((self.admitting is None) or self.admitting.shutdown_ready) and
            all(
                owner.shutdown_ready
                for owner in self.claims.live_owners()
            ) and
            self.api.retirement_confirmed and
            self.publisher.retirement_confirmed and
            (not self.publisher.withdrawal_required)
        )

    def withdraw_host(self, host, cause):
        """Withdraw all dependent offerings without releasing their Attempt owners."""

        if host not in self.unavailable_hosts:
            self.unavailable_hosts[host] = cause

        for (ordinal, offering) in enumerate(self.offerings, start=1):
            if offering.host not in self.unavailable_hosts:
                problem = self._held_capacity_problem(offering)

                if problem is None:
                    continue

                recovery_log.warning("Withdrawing offering %d because unresolved Attempts need its capacity. %s", ordinal, problem)

            self.cursors[offering.announcement.analysis_kind_ref] = None

        if not (
            (self.host_failure_policy is HostFailurePolicy.WITHDRAW) and (len(self.unavailable_hosts) < len(self.hosts))
        ):
            # silent-defaults: allow-contract -- Native exit receipts stay in unavailable_hosts; only exceptions can be chained.
            exception_cause = cause if isinstance(cause, BaseException) else None

            if exception_cause is None:
                # Native exit receipts contain process identity and status, not scientific input.
                log.error(f"Scientific host exited; {cause=}")

            raise RuntimeError(
                f"Cannot continue the job service: {len(self.unavailable_hosts)=} of {len(self.hosts)=} scientific hosts are unavailable under {self.host_failure_policy=}"
            ) from exception_cause

        if not self.available_offerings:
            log.error("Unresolved Attempts leave no capacity for any remaining offering. Stopping admission.")
            self.stopping.set()

    async def observe_worker(self, host):
        """Retain original worker loss, including uncertain monitor failures."""

        try:
            exited = await host.observe_exit(wait_seconds=self.policy.feed_seconds)
        except TimeoutError:
            return
        except Exception as cause:
            exited = cause

        if not self.stopping.is_set():
            self.withdraw_host(host, exited)

    async def watch_worker(self, host):
        """One passive observer covers every offering on the same native host."""

        while (not self.stopping.is_set()) and (host not in self.unavailable_hosts):
            await self.observe_worker(host)

    async def pause(self, seconds):
        """Wait for the interval or return early when shutdown is requested."""

        try:
            await asyncio.wait_for(self.stopping.wait(), timeout=seconds)
        # silent-defaults: allow-exception-outcome -- The polling interval elapsed without a stop request
        except TimeoutError:
            return False

        return True

    @staticmethod
    def unconfirmed_phase_notice(_attempt, phase: str, failure: ApiFailure) -> None:
        """The executor still needs a fresh allowed observation before effects."""
        status = failure.status
        recovery_log.warning(
            "The API did not confirm the %s phase (HTTP status %s). Checking the Attempt before continuing.",
            phase,
            status if status is not None else "unavailable",
        )

    @staticmethod
    def retry_notice(*details):
        """All SDK retry callbacks end with the failure and proposed wait."""
        (failure, seconds) = details[-2:]

        if isinstance(failure, ApiFailure):
            status = failure.status
            recovery_log.warning(
                "Retry scheduled in %.3g seconds for %s (HTTP status %s).",
                seconds,
                failure.operation,
                status if status is not None else "unavailable",
            )
        else:
            recovery_log.warning(
                "Retrying delivery of the retained result in %.3g seconds (%s).",
                seconds,
                type(failure).__name__,
            )

    @staticmethod
    def recovery_notice(*details):
        """Use only the SDK operation name, never the retained Attempt or cause."""
        failure = details[-1]
        recovery_log.info("API operation recovered (%s).", failure.operation)


def prepare_job_service(
    service: dict,
    *,
    allowed_job_states: frozenset[str],
) -> tuple[ServiceAdmissionSettings, Callable[..., JobService]]:
    """Admit the standard service table before opening any scientific hosts.

    The caller sizes offerings from the returned admission policy. Supply them
    and the host, shutdown and reporting policies to the bound constructor.
    """
    admission = ServiceAdmissionSettings.from_config(service)
    policy = JobServicePolicy(**service["policy"])
    notices = {"on_retry": JobService.retry_notice, "on_recovered": JobService.recovery_notice}
    observation = ObservationRecovery(**service["observation_recovery"], **notices)
    condition = ConditionRecovery(**service["condition_recovery"], **notices)
    initial_seconds = service["delivery_retry"]["initial_seconds"]
    max_seconds = service["delivery_retry"]["max_seconds"]

    require_execution_settings(
        allowed_job_states=allowed_job_states,
        poll_seconds=policy.observation_seconds,
        task_settle_seconds=policy.settle_seconds,
    )

    require_delivery_retry_settings(initial_seconds, max_seconds)

    factory = partial(
        JobService,
        limits=admission.limits,
        maximum_preparations=admission.maximum_preparations,
        policy=policy,
        allowed_job_states=allowed_job_states,
        delivery_retry_initial_seconds=initial_seconds,
        delivery_retry_max_seconds=max_seconds,
        observation_recovery=observation,
        condition_recovery=condition,
        new_hello_retry_policy=partial(fixed_hello_retry_policy, retry_seconds=observation.backoff_max_seconds),
        on_hello_accepted=None,
    )

    return (admission, factory)
