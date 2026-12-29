"""A provider service preserves Attempt ordering and selected results through stop."""

import asyncio
from dataclasses import asdict, replace
import json
from itertools import chain, repeat
from typing import TYPE_CHECKING, Never
import unittest
from unittest.mock import patch, AsyncMock
from nmr_diagnostics import DiagnosticError, Sensitivity, sensitivity

from provider_core.analysis import AnalysisFailure, AnalysisOutcomeUnresolved, PreparedAnalysis
from provider_core.attempt_record import TerminalOperation
from provider_core.validation.upstream.nmr.v1.attempt_request import read_complete_body, read_fail_body
from tests.fakes.outcomes import FailureCode
from provider_core.chat import ChatFailed
from provider_core.controller import ControllerFailed
from provider_core.api_errors import ApiFailure
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.delivery_client import DeliveryUnavailable
from provider_core.delivery_store import DeliveryFull
from provider_core.transport import ExchangeFailed, HttpResponse
from provider_core.execution import ConditionRecovery, ObservationRecovery
from tests.fakes.attempts import competing_start_problem, observation, progress_response, start_response
from tests.fakes.job_input import response
from provider_core.job_service import JobOffering, JobService, JobServicePolicy, HostFailurePolicy, prepare_job_service
from provider_core.ownership import LiveAttemptLimits, LiveCapacityFull
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from tests.fakes.api import Transport, api, reply as api_reply, response_headers
from tests.fakes.checkpoint_execution import RecordingDelivery, CausalDelivery
from tests.fakes.controller import lifecycle_replies
from tests.fakes.hello import EXAMPLE_PROVIDER_DESCRIPTION, receipt
from tests.fakes.job_feed import page
from tests.fakes.job_service import JobApi, ResidentWorker, job_service
from tests.fakes.live_analysis import LiveSession

if TYPE_CHECKING:
    from provider_core.validation.upstream.nmr.v1.job_feed import JobPage


class JobServiceTests(unittest.IsolatedAsyncioTestCase):
    def test_retry_notices_keep_the_operation_and_delay_without_rendering_protected_arguments(self) -> None:
        """All callback shapes carry protected Attempt, phase or failure details."""
        failure = ApiFailure("read Job input", "PRIVATE reason", response=api_reply(b"PRIVATE", status=503))
        with self.assertLogs("provider_core.job_service.recovery", level="INFO") as reported:
            JobService.retry_notice("PRIVATE record", failure, 17)
            JobService.recovery_notice("PRIVATE record", failure)
            JobService.retry_notice("PRIVATE record", "PRIVATE phase", "PRIVATE code", failure, 17)
            JobService.recovery_notice("PRIVATE record", "PRIVATE phase", "PRIVATE code", failure)
            JobService.retry_notice("PRIVATE record", DeliveryUnavailable("PRIVATE refusal"), 4)
            JobService.retry_notice("PRIVATE record", DeliveryFull("PRIVATE limits"), 8)

        self.assertNotIn("PRIVATE", "".join(reported.output))
        self.assertEqual(["WARNING", "INFO"] * 2 + ["WARNING", "WARNING"], [r.levelname for r in reported.records])

        for warning, recovery in (reported.output[:2], reported.output[2:4]):
            self.assertIn("read Job input", warning)
            self.assertIn("503", warning)
            self.assertIn("17", warning)
            self.assertIn("read Job input", recovery)

        self.assertIn("DeliveryUnavailable", reported.output[-2])
        self.assertIn("DeliveryFull", reported.output[-1])

    def test_each_offering_must_fit_empty_service_capacity_before_api_creation(self):
        new_api_calls = []

        def new_api():
            new_api_calls.append(None)

            raise AssertionError("API factories must not run for an impossible offering capacity")

        with self.assertRaisesRegex(ValueError, "maximum_terminal_bytes=262144"):
            job_service(
                offerings=(
                    JobOffering(
                        AnalysisOffering("smaller", "Smaller allowance"),
                        ResidentWorker(),
                        "test-provider",
                        "one",
                        LiveSession,
                        maximum_terminal_bytes=131072,
                    ),
                    JobOffering(
                        AnalysisOffering("larger", "Larger allowance"),
                        ResidentWorker(),
                        "test-provider",
                        "one",
                        LiveSession,
                        maximum_terminal_bytes=262144,
                    ),
                ),
                limits=LiveAttemptLimits(8, 131072, 200000, 65536),
                new_api=new_api,
                new_delivery=lambda: None,
                stopping=asyncio.Event(),
                execution_stopping=asyncio.Event(),
                reporting=ReportingSettings.emergency(),
            )

        self.assertEqual([], new_api_calls)

    async def test_offering_policy_reaches_preflight_claim_start_and_discovery(self) -> None:
        stopping = asyncio.Event()
        fixture = JobApi()
        fixture.jobs = {"job:wide": ("nmr_predict", b"wide input")}
        session = LiveSession()
        session.content = b"x" * 150000
        delivery = CausalDelivery()

        settings = {
            "limits": asdict(LiveAttemptLimits(1, 262144, 262144, 65536)),
            "maximum_preparations": 1,
            "maximum_terminal_bytes": 262144,
            "policy": {
                "feed_seconds": 0.01,
                "hello_seconds": 10,
                "observation_seconds": 1,
                "drain_retry_seconds": 0.02,
                "settle_seconds": 1,
                "start_window_seconds": 37,
                "start_maximum_replays": 0,
                "discovery_page_size": 7,
            },
            "delivery_retry": {"initial_seconds": 0.01, "max_seconds": 0.02},
            "observation_recovery": {"gap_seconds": 90, "backoff_max_seconds": 0.02},
            "condition_recovery": {"window_seconds": 90, "backoff_max_seconds": 0.02},
        }

        (admission, new_service) = prepare_job_service(settings, allowed_job_states=frozenset({"open"}))
        settings["delivery_retry"]["initial_seconds"] = 1

        with self.assertRaisesRegex(ValueError, "initial_seconds"):
            prepare_job_service(settings, allowed_job_states=frozenset({"open"}))

        service = new_service(
            provider_ref="provider:example",
            display_name="Test provider",
            description=EXAMPLE_PROVIDER_DESCRIPTION,
            host_failure_policy=HostFailurePolicy.STOP,
            pre_start_delay_seconds=None,
            offerings=(
                JobOffering(
                    announcement=AnalysisOffering("nmr_predict", "Test science"),
                    host=ResidentWorker(),
                    consumer_id="test-provider",
                    generation="one",
                    new_session=lambda: session,
                    maximum_terminal_bytes=admission.maximum_terminal_bytes,
                ),
            ),
            new_api=fixture.new_api,
            new_delivery=lambda: delivery,
            stopping=stopping,
            execution_stopping=stopping,
        )

        discovery_limits = []
        original_jobs = service.api.jobs

        async def jobs(**arguments):
            discovery_limits.append(arguments["limit"])

            return await original_jobs(**arguments)

        service.api.jobs = jobs
        capacity_allowances = []
        original_require_capacity = service.claims.require_capacity

        def require_capacity(**arguments):
            capacity_allowances.append(arguments["terminal_bytes"])

            return original_require_capacity(**arguments)

        service.claims.require_capacity = require_capacity
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(delivery.wait_for_offers(1), 2)
            (controller,) = service.claims.live_owners()
            claim = controller._claim
            offer = delivery.offers[0]

            self.assertGreaterEqual(len(capacity_allowances), 2)
            self.assertTrue(all((allowance == 262144) for allowance in capacity_allowances))
            self.assertEqual(262144, claim.maximum_terminal_bytes)
            self.assertEqual(262144, controller._maximum_terminal_bytes)
            self.assertEqual(37, controller._start_policy.window_seconds)
            self.assertEqual(0, controller._start_policy.maximum_replays)
            self.assertTrue(discovery_limits)
            self.assertTrue(all((limit == 7) for limit in discovery_limits))
            self.assertIs(TerminalOperation.COMPLETE, offer.operation)
            (_, result) = read_complete_body(offer.body, execution_attempt_ref=offer.execution_attempt_ref)

            self.assertEqual(session.content, result)

            delivery.answer("accepted")
            stopping.set()
            await asyncio.wait_for(task, 3)
        finally:
            delivery.release_for_teardown()
            stopping.set()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)

    async def test_different_start_conflict_remains_fatal_with_its_original_evidence(self) -> None:
        fixture = JobApi()
        conflict = competing_start_problem().replace(b"job_already_attempted_by_provider", b"provider_attempt_key_conflict")
        fixture.next_start_reply["job:runtime"] = api_reply(conflict, status=409)
        session = LiveSession()
        stopping = asyncio.Event()
        delivery = RecordingDelivery()
        service = job_service(
            offerings=(JobOffering(
                AnalysisOffering("runtime", "Test science"), ResidentWorker(), "test-provider", "one", lambda: session,
            ),),
            limits=LiveAttemptLimits(1, 262144, 131072),
            new_api=fixture.new_api,
            new_delivery=lambda: delivery,
            stopping=stopping,
            execution_stopping=stopping,
        )
        with self.assertRaises(ExceptionGroup) as caught:
            await asyncio.wait_for(service.serve(), 3)

        self.assertIsNotNone(caught.exception.subgroup(
            lambda error: isinstance(error.__cause__, ApiFailure) and
            error.__cause__.problem_code == "provider_attempt_key_conflict"
        ))
        self.assertEqual(["retire"], session.events)
        self.assertEqual([], delivery.delivery_outcomes)

    async def test_preparation_fail_acceptance_precedes_next_start_and_complete(self) -> None:
        class RefusingSession(LiveSession):
            async def prepare(self, acknowledged, instructions, *, report_condition) -> AnalysisFailure:
                self.events.append("prepare")
                self.instructions = instructions

                return AnalysisFailure(
                    code=FailureCode.INPUT_REJECTED,
                    message="The first input cannot be interpreted.",
                    error=DiagnosticError("The supplied peaks have no calibrated region."),
                )

        first = await self._fail_then_complete(RefusingSession())
        (code, message, diagnostic) = read_fail_body(first.body, execution_attempt_ref=first.execution_attempt_ref)

        self.assertEqual(FailureCode.INPUT_REJECTED.value, code)
        self.assertIn("no calibrated region", message)
        self.assertIsNotNone(diagnostic)

    async def test_unexpected_preparation_error_is_private_and_the_next_job_runs(self) -> None:
        class BrokenPreparation(LiveSession):
            async def prepare(self, acknowledged, instructions, *, report_condition):
                await super().prepare(acknowledged, instructions, report_condition=report_condition)
                raise DiagnosticError("Private conformer failure") from ValueError("PRIVATE_SOURCE")

        with patch("provider_core.diagnostics.write_notice") as notices:
            first = await self._fail_then_complete(BrokenPreparation())

        (code, message, diagnostic) = read_fail_body(first.body, execution_attempt_ref=first.execution_attempt_ref)

        self.assertEqual("preparation_failed", code)

        reference = diagnostic["nodes"][0]["occurrence"]

        self.assertIn(reference, message)
        self.assertNotIn(b"Private conformer failure", first.body)
        self.assertNotIn(b"PRIVATE_SOURCE", first.body)

        notice = next(call.args[0] for call in notices.call_args_list if reference.encode() in call.args[0])

        self.assertIn(b"Private conformer failure", notice)
        self.assertIn(b"ValueError", notice)

    async def _fail_then_complete(self, refused: LiveSession):
        """Keep the next START blocked until the relay accepts the first failure."""

        stopping = asyncio.Event()
        events = []
        fixture = JobApi()

        fixture.jobs = {
            "job:first": ("nmr_predict", b"first"),
            "job:second": ("nmr_predict", b"second"),
        }

        class Starts(list):
            def append(self, job_ref: str) -> None:
                events.append(("start", job_ref))
                super().append(job_ref)

        class LocalAcceptance(CausalDelivery):
            async def submit(self, item):
                accepted = await super().submit(item)

                events.append(("accepted", item.job_ref))

                if item.job_ref == "job:second":
                    stopping.set()

                return accepted

        fixture.started = Starts()
        following = LiveSession()
        sessions = iter((refused, following))
        delivery = LocalAcceptance()

        service = job_service(
            offerings=(
                JobOffering(
                    AnalysisOffering("nmr_predict", "Test science"),
                    ResidentWorker(),
                    "test-provider",
                    "one",
                    lambda: next(sessions),
                ),
            ),
            limits=LiveAttemptLimits(1, 262144, 131072),
            new_api=fixture.new_api,
            new_delivery=lambda: delivery,
            stopping=stopping,
            execution_stopping=stopping,
        )

        watch_held_capacity = asyncio.Event()
        capacity_blocked = asyncio.Event()
        original_require_capacity = service.claims.require_capacity

        def require_capacity(**arguments) -> None:
            try:
                original_require_capacity(**arguments)
            except LiveCapacityFull:
                if watch_held_capacity.is_set() and delivery.awaiting_answer:
                    capacity_blocked.set()

                raise

        service.claims.require_capacity = require_capacity
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(delivery.wait_for_offers(1), 2)
            watch_held_capacity.set()
            await asyncio.wait_for(capacity_blocked.wait(), 2)
            first = delivery.offers[0]

            self.assertIs(TerminalOperation.FAIL, first.operation)
            self.assertEqual("job:first", fixture.attempts[first.execution_attempt_ref])
            self.assertEqual(["job:first"], fixture.started)
            self.assertEqual([], delivery.delivery_outcomes)

            delivery.answer("accepted")
            await asyncio.wait_for(delivery.wait_for_offers(2), 2)
            second = delivery.offers[1]

            self.assertIs(TerminalOperation.COMPLETE, second.operation)
            self.assertEqual("job:second", fixture.attempts[second.execution_attempt_ref])
            (_, result) = read_complete_body(second.body, execution_attempt_ref=second.execution_attempt_ref)

            self.assertEqual(b"result", result)
            self.assertNotEqual(first.execution_attempt_ref, second.execution_attempt_ref)
            self.assertLess(events.index(("accepted", "job:first")), events.index(("start", "job:second")))

            delivery.answer("accepted")
            await asyncio.wait_for(task, 3)
            self.assertEqual(["job:first", "job:second"], fixture.started)
            self.assertEqual([first, second], delivery.delivery_outcomes)
            self.assertEqual(["prepare", "retire"], refused.events)
            self.assertEqual(["prepare", "execute", "retire"], following.events)

            self.assertNotEqual(
                refused.instructions.identity.input_fingerprint,
                following.instructions.identity.input_fingerprint
            )

            self.assertEqual((), service.claims.live_owners())
            self.assertTrue(service.shutdown_ready)

            return first
        finally:
            delivery.release_for_teardown()
            stopping.set()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)

    async def test_pre_start_delay_rechecks_stop_host_and_capacity(self):
        for changed in ("stop", "host", "capacity"):
            with self.subTest(changed=changed):
                stopping = asyncio.Event()
                (waiting, release) = (asyncio.Event(), asyncio.Event())
                delay = [0.0]

                (service, _) = self.service(
                    session=LiveSession(),
                    delivery=RecordingDelivery(),
                    stopping=stopping,
                    pre_start_delay_seconds=lambda: delay[0],
                )

                offering = service.offerings[0]
                original_jobs = service.api.jobs

                async def jobs(**query):
                    result = await original_jobs(**query)
                    delay[0] = 5.0

                    return result

                service.api.jobs = AsyncMock(side_effect=jobs)
                start_job = AsyncMock()
                service.start_job = start_job
                pause_count = 0

                async def pause(_seconds):
                    nonlocal pause_count
                    pause_count += 1

                    if pause_count == 1:
                        waiting.set()
                        await release.wait()

                        return stopping.is_set()

                    stopping.set()

                    return True

                service.pause = pause
                capacity_checks = []

                def require_capacity(**_kwargs):
                    capacity_checks.append(True)

                    if changed == "capacity":
                        raise LiveCapacityFull("fixture capacity changed during readiness wait")

                service.claims.require_capacity = require_capacity

                if changed == "capacity":
                    service.claims.live_owners = lambda: (object(),)

                task = asyncio.create_task(service._discover(None))

                try:
                    await asyncio.wait_for(waiting.wait(), 2)
                    delay[0] = 0.0

                    if changed == "stop":
                        stopping.set()
                    elif changed == "host":
                        service.unavailable_hosts[offering.host] = RuntimeError("worker withdrew")

                    release.set()
                    await asyncio.wait_for(task, 2)
                    start_job.assert_not_awaited()

                    if changed in ("stop", "host"):
                        self.assertEqual([], capacity_checks)
                    else:
                        self.assertEqual([True], capacity_checks)
                finally:
                    release.set()
                    stopping.set()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_pre_start_delay_failure_preserves_cause_and_service_owners(self):
        stopping = asyncio.Event()
        cause = RuntimeError("consumer readiness source failed")
        reads = 0

        def delay():
            nonlocal reads
            reads += 1

            if reads == 1:
                return 0.0

            raise cause

        (service, _) = self.service(
            session=LiveSession(),
            delivery=RecordingDelivery(),
            stopping=stopping,
            pre_start_delay_seconds=delay,
        )

        original_jobs = service.api.jobs

        async def jobs(**query):
            return await original_jobs(**query)

        service.api.jobs = AsyncMock(side_effect=jobs)
        start_job = AsyncMock()
        service.start_job = start_job

        with self.assertRaises(BaseException) as caught:
            await service.serve()

        def leaves(error):
            if isinstance(error, BaseExceptionGroup):
                return tuple(leaf for child in error.exceptions for leaf in leaves(child))

            return (error,)

        self.assertTrue(any((leaf is cause) for leaf in leaves(caught.exception)))
        start_job.assert_not_awaited()
        self.assertEqual((), service.claims.live_owners())
        self.assertIsNone(service.api.pending_owner)
        self.assertTrue(service.api.retirement_confirmed)
        self.assertTrue(service.publisher.retirement_confirmed)
        self.assertTrue(service.shutdown_ready)

    async def test_pre_start_delay_stops_before_discovery(self):
        stopping = asyncio.Event()
        entered = asyncio.Event()

        (service, _) = self.service(
            session=LiveSession(),
            delivery=RecordingDelivery(),
            stopping=stopping,
            pre_start_delay_seconds=lambda: 600.0,
        )

        service.api.jobs = AsyncMock(side_effect=AssertionError("cooldown must precede feed discovery"))

        async def wait_for_stop(_seconds):
            entered.set()
            await stopping.wait()

            return True

        service.pause = wait_for_stop
        task = asyncio.create_task(service._discover(None))

        try:
            await asyncio.wait_for(entered.wait(), 2)
            stopping.set()
            await asyncio.wait_for(task, 2)
            service.api.jobs.assert_not_awaited()
        finally:
            stopping.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_next_job_starts_after_shared_consumer_cooldown(self):
        loop = asyncio.get_running_loop()
        stopping = asyncio.Event()
        fixture = JobApi()

        fixture.jobs = {
            "job:first": ("nmr_predict", b"first"),
            "job:second": ("nmr_predict", b"second"),
        }

        first_delivered = asyncio.Event()
        second_started = asyncio.Event()
        cooldown_seen = asyncio.Event()
        cooldown_until = [0.0]

        class Starts(list):
            def __init__(self):
                super().__init__()
                self.times = []

            def append(self, job_ref):
                super().append(job_ref)
                self.times.append(loop.time())

                if job_ref == "job:second":
                    second_started.set()

        fixture.started = Starts()

        class Delivery(RecordingDelivery):
            async def submit(self, item):
                accepted = await super().submit(item)

                if item.job_ref == "job:first":
                    cooldown_until[0] = loop.time() + 0.15

                    first_delivered.set()
                else:
                    stopping.set()

                return accepted

        delivery = Delivery()

        def pre_start_delay_seconds():
            remaining = max(0.0, cooldown_until[0] - loop.time())

            if remaining > 0:
                cooldown_seen.set()

            return remaining

        service = job_service(
            offerings=(
                JobOffering(
                    AnalysisOffering("nmr_predict", "Test science"),
                    ResidentWorker(),
                    "test-provider",
                    "one",
                    LiveSession,
                ),
            ),
            limits=LiveAttemptLimits(1, 131072, 131072),
            policy=JobServicePolicy(0.01, 10, 0.01, 0.02, 1),
            new_api=fixture.new_api,
            new_delivery=lambda: delivery,
            stopping=stopping,
            execution_stopping=stopping,
            pre_start_delay_seconds=pre_start_delay_seconds,
        )

        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(first_delivered.wait(), 2)
            await asyncio.wait_for(cooldown_seen.wait(), 1)
            self.assertEqual(["job:first"], fixture.started)
            await asyncio.wait_for(second_started.wait(), 2)
            self.assertGreaterEqual(fixture.started.times[1], cooldown_until[0])
            await asyncio.wait_for(task, 3)
            self.assertEqual(["job:first", "job:second"], fixture.started)
        finally:
            stopping.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_discovery_warning_keeps_status_and_cause_without_source_or_secret_echo(self):
        stopping = asyncio.Event()

        (service, _) = self.service(
            session=LiveSession(),
            delivery=RecordingDelivery(),
            stopping=stopping,
            diagnostic_secrets=("UNLABELLED-CONFIGURED-SECRET",),
        )

        retired = asyncio.Event()
        cause = ValueError("PRIVATE-SOURCE-DETAIL")

        failure = ApiFailure(
            "list Jobs",
            "API response document was rejected",
            cause=cause,
            response=HttpResponse(503, ((b"x-request-id", b"UNLABELLED-CONFIGURED-SECRET"),), b"PRIVATE-BODY"),
        )

        with (
            patch.object(service.api, "jobs", new=AsyncMock(side_effect=failure)),
            patch.object(service.api, "retire", new=AsyncMock(side_effect=lambda **_: retired.set())),
            patch.object(service.api, "can_retry_job_discovery", side_effect=lambda error: retired.is_set()),
            patch.object(service, "pause", new=AsyncMock(side_effect=lambda seconds: stopping.set())),
            self.assertLogs("provider_core.job_service", level="WARNING") as reported,
        ):
            await service._discover(None)

        self.assertEqual(1, len(reported.output))
        self.assertIn("ApiFailure", reported.output[0])
        self.assertIn("503", reported.output[0])
        self.assertIn("ValueError", reported.output[0])

        for private in ("PRIVATE-SOURCE-DETAIL", "PRIVATE-BODY", "UNLABELLED-CONFIGURED-SECRET"):
            self.assertNotIn(private, reported.output[0])

    def service(self, *, session, delivery, stopping, diagnostic_secrets=(), pre_start_delay_seconds=None, **policies):
        jobs_page = page()
        jobs_page['next_cursor'] = None
        discovery = Transport(api_reply(json.dumps(jobs_page).encode()))

        # A slower Attempt may allow another poll; the feed then has no new jobs.
        empty_page = {**jobs_page, "jobs": []}

        discovery.replies = chain(discovery.replies, repeat(api_reply(json.dumps(empty_page).encode())))
        hello = Transport(api_reply(receipt()), api_reply(receipt()))
        attempt = Transport(*lifecycle_replies())
        transports = iter((discovery, hello, attempt))

        policies.setdefault("execution_stopping", stopping)

        service = job_service(
            offerings=(
                JobOffering(
                    announcement=AnalysisOffering('nmr_predict', 'Test science'),
                    host=ResidentWorker(),
                    consumer_id='test-provider',
                    generation='one',
                    new_session=lambda: session,
                ),
            ),
            limits=LiveAttemptLimits(1, 262144, 131072),
            new_api=lambda: api(next(transports), 'https://api.example'),
            new_delivery=lambda: delivery,
            stopping=stopping,
            diagnostic_secrets=diagnostic_secrets,
            pre_start_delay_seconds=pre_start_delay_seconds,
            **policies,
        )

        return (service, hello)

    async def test_admission_stop_can_drain_an_already_admitted_scientific_call(self):
        (stopping, execution_stopping) = (asyncio.Event(), asyncio.Event())
        (entered, release) = (asyncio.Event(), asyncio.Event())
        session = LiveSession()
        prepare = session.prepare

        async def held(acknowledged, instructions, *, report_condition):
            entered.set()
            await release.wait()

            # This is the real Controller capability after the last await, not
            # the fixture merely ignoring the admission stop.
            report_condition.require_execution()

            return await prepare(acknowledged, instructions, report_condition=report_condition)

        session.prepare = held
        delivery = RecordingDelivery()

        (service, _) = self.service(
            session=session,
            delivery=delivery,
            stopping=stopping,
            execution_stopping=execution_stopping
        )

        # The polling endpoint drops out while the accepted Attempt is still
        # running. A stop must interrupt even a long Retry-After immediately.
        discovery = service.api._transport
        unavailable = api_reply(b"{}", status=503, headers=((b"retry-after", b"3600"),))
        discovery.replies = iter((next(discovery.replies), unavailable))
        waiting = asyncio.Event()
        pause = service.pause

        async def observe_pause(seconds):
            if seconds >= 3600:
                waiting.set()
            return await pause(seconds)

        service.pause = observe_pause
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.wait_for(waiting.wait(), 2)
            stopping.set()
            release.set()
            await asyncio.wait_for(task, 3)
            self.assertFalse(execution_stopping.is_set())
            self.assertEqual(['prepare', 'execute', 'retire'], session.events)
            self.assertEqual(1, len(delivery.delivery_outcomes))
            self.assertEqual((), service.claims.live_owners())
            self.assertTrue(service.shutdown_ready)
        finally:
            stopping.set()
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    def test_hello_retry_policy_requires_an_explicit_callable(self):
        for factory in (None, lambda _api: None):
            with self.subTest(factory=factory):
                with self.assertRaisesRegex(TypeError, 'Hello retry policy'):
                    self.service(
                        session=LiveSession(),
                        delivery=RecordingDelivery(),
                        stopping=asyncio.Event(),
                        new_hello_retry_policy=factory,
                    )

    async def test_supplied_policies_recover_a_closed_job_without_replacing_science(self):
        stopping = asyncio.Event()
        (recovered, notices) = ([], [])
        science = LiveSession()
        original_prepare = science.prepare

        async def prepare(acknowledged, instructions, *, report_condition):
            await report_condition('waiting_capacity')
            await report_condition(None)

            return await original_prepare(acknowledged, instructions, report_condition=report_condition)

        science.prepare = prepare
        delivery = CausalDelivery()

        observation_recovery = ObservationRecovery(
            0.4,
            0.021,
            lambda *facts: notices.append(('observation', facts)),
            lambda *facts: recovered.append(('observation', facts)),
        )

        condition_recovery = ConditionRecovery(
            0.6,
            0.031,
            lambda *facts: notices.append(('condition', facts)),
            lambda *facts: recovered.append(('condition', facts)),
        )

        hello_owners = []

        def new_hello_retry_policy(api):
            def retry(failure):
                self.assertTrue(api.retirement_confirmed)
                self.assertTrue(api.can_refresh_hello(failure))
                hello_owners.append(api)

                return 0.001

            return retry

        (service, hello) = self.service(
            session=science,
            delivery=delivery,
            stopping=stopping,
            allowed_job_states=frozenset({'open', 'closed'}),
            delivery_retry_initial_seconds=0.003,
            delivery_retry_max_seconds=0.005,
            observation_recovery=observation_recovery,
            condition_recovery=condition_recovery,
            new_hello_retry_policy=new_hello_retry_policy,
        )

        unavailable = api_reply(b'{}', status=503)
        hello.replies = iter((unavailable, api_reply(receipt()), api_reply(receipt())))

        attempt = Transport(
            api_reply(start_response()),
            unavailable,
            api_reply(observation(job_state='closed')),
            api_reply(response()),
            api_reply(progress_response()),
            unavailable,
            api_reply(progress_response(condition_code='waiting_capacity')),
            api_reply(progress_response()),
            api_reply(observation(job_state='closed')),
            api_reply(progress_response(phase='running')),
            api_reply(observation(job_state='closed')),
            api_reply(observation(job_state='closed')),
        )

        service.new_api = lambda: api(attempt, 'https://api.example')
        delivery_delays = []
        service.retry_notice = lambda _record, _failure, seconds: delivery_delays.append(seconds)
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(delivery.wait_for_offers(1), 2)
            delivery.answer('full')
            await asyncio.wait_for(delivery.wait_for_offers(2), 2)
            delivery.answer('full')
            await asyncio.wait_for(delivery.wait_for_offers(3), 2)
            stopping.set()
            delivery.answer('accepted')
            await asyncio.wait_for(task, 3)
            self.assertEqual(['prepare', 'execute', 'retire'], science.events)
            self.assertEqual(['observation', 'condition'], [kind for (kind, _) in notices])
            self.assertEqual(['observation', 'condition'], [kind for (kind, _) in recovered])
            self.assertEqual(2, len(delivery_delays))

            for (seconds, nominal) in zip(delivery_delays, (0.003, 0.005), strict=True):
                self.assertGreaterEqual(seconds, nominal / 2)
                self.assertLessEqual(seconds, nominal)

            self.assertEqual([service.publisher.api], hello_owners)
            self.assertEqual((), service.claims.live_owners())
        finally:
            stopping.set()
            delivery.release_for_teardown()
            await asyncio.gather(task, return_exceptions=True)

    async def test_configured_secret_reaches_attempt_projection_even_when_operator_output_fails(self):
        stopping = asyncio.Event()

        class FailedSession(LiveSession):
            async def execute(self, prepared, *, report_condition):
                self.events.append("execute")

                with sensitivity(Sensitivity.INPUT, independent=True):
                    expected_points = 128
                    got_points = 127
                    calibration_label = "UNLABELLED-CONFIGURED-SECRET"

                    self.failure = AnalysisFailure(
                        code=FailureCode.INPUT_REJECTED,
                        message="Cannot decode spectrum.",
                        error=DiagnosticError(t"{expected_points=} but {got_points=}; {calibration_label=}"),
                    )

                return self.failure

        class StopAfterDelivery(RecordingDelivery):
            async def submit(self, delivery_item):
                accepted = await super().submit(delivery_item)

                stopping.set()

                return accepted

        session = FailedSession()
        delivery = StopAfterDelivery()

        (service, _) = self.service(
            session=session,
            delivery=delivery,
            stopping=stopping,
            diagnostic_secrets=("UNLABELLED-CONFIGURED-SECRET",),
        )

        with patch(
            "provider_core.diagnostic_reporting.AttemptDiagnostic.emit_operator",
            side_effect=OSError("broken diagnostic sink"),
        ):
            await asyncio.wait_for(service.serve(), timeout=3)

        self.assertEqual(["prepare", "execute", "retire"], session.events)
        self.assertEqual(1, len(delivery.delivery_outcomes))
        body = json.loads(delivery.delivery_outcomes[0].body)

        self.assertEqual(session.failure.code.value, body["failure_code"])
        self.assertIn(session.failure.error.occurrence, body["failure_message"])
        self.assertIn("expected_points=128", body["failure_message"])
        self.assertIn("got_points=127", body["failure_message"])
        self.assertNotIn("UNLABELLED-CONFIGURED-SECRET", body["failure_message"])
        self.assertEqual((), service.claims.live_owners())

    def test_shutdown_report_preserves_redacted_original_failure_graph(self):
        (service, _) = self.service(session=LiveSession(), delivery=RecordingDelivery(), stopping=asyncio.Event())
        service.diagnostic_secrets = ("unlabelled-private-key",)

        try:
            raise ChatFailed("http_status", "Endpoint refused unlabelled-private-key")
        except ChatFailed as cause:
            failure = RuntimeError("Attempt shutdown incomplete")
            failure.__cause__ = cause

        with self.assertLogs("provider_core.job_service", level="ERROR") as captured:
            service.report_failure(failure)

        output = captured.output[0]

        self.assertIn("ChatFailed", output)
        self.assertIn("Endpoint refused", output)
        self.assertIn("relationships", output)
        self.assertIn("[redacted]", output)
        self.assertNotIn("unlabelled-private-key", output)

    async def test_job_reaches_delivery_and_withdraws_on_stop(self):
        stopping = asyncio.Event()
        session = LiveSession()

        class StopAfterDelivery(RecordingDelivery):
            async def submit(self, delivery_item):
                accepted = await super().submit(delivery_item)

                stopping.set()

                return accepted

        delivery = StopAfterDelivery()
        (service, hello) = self.service(session=session, delivery=delivery, stopping=stopping)

        await asyncio.wait_for(service.serve(), timeout=3)
        self.assertEqual(['prepare', 'execute', 'retire'], session.events)
        self.assertEqual(1, len(delivery.delivery_outcomes))
        self.assertEqual((), service.claims.live_owners())
        self.assertIsNone(service.admitting)
        self.assertFalse(service.publisher.withdrawal_required)
        self.assertEqual(2, len(hello.calls))

    async def test_stop_while_delivery_is_full_keeps_the_original_result(self) -> None:
        """Withdraw before handoff and deliver the selected bytes without repeating science."""
        stopping = asyncio.Event()
        session = LiveSession()
        delivery = CausalDelivery()
        withdrawn = asyncio.Event()

        def accepted(_receipt) -> None:
            if stopping.is_set():
                withdrawn.set()

        (service, hello) = self.service(
            session=session, delivery=delivery, stopping=stopping, on_hello_accepted=accepted,
        )
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(delivery.wait_for_offers(1), timeout=2)
            original = delivery.offers[0].body

            stopping.set()
            await asyncio.wait_for(withdrawn.wait(), timeout=2)
            self.assertEqual([], json.loads(hello.calls[-1][0].content)["analysis_offerings"])
            self.assertFalse(service.shutdown_ready)
            self.assertTrue(delivery.awaiting_answer)
            delivery.answer('full')
            await asyncio.wait_for(delivery.wait_for_offers(2), timeout=2)
            self.assertFalse(task.done())
            self.assertEqual(1, session.events.count('execute'))
            self.assertEqual(original, delivery.offers[1].body)
            delivery.answer('accepted')
            await asyncio.wait_for(task, timeout=3)
            self.assertEqual((), service.claims.live_owners())
            self.assertTrue(service.shutdown_ready)
            self.assertEqual(2, len(hello.calls))
        finally:
            delivery.release_for_teardown()
            stopping.set()

            if not task.done():
                await asyncio.wait_for(task, timeout=3)

    async def test_lost_withdrawal_reply_does_not_cancel_admitted_preparation(self) -> None:
        """Admitted work retains permission even when withdrawal cannot be confirmed."""
        stopping = asyncio.Event()
        refused = asyncio.Event()
        lost = ExchangeFailed("Withdrawal reply lost")

        class HeldPreparation(LiveSession):
            async def prepare(self, acknowledged, instructions, *, report_condition) -> PreparedAnalysis:
                stopping.set()
                await asyncio.wait_for(refused.wait(), 2)
                report_condition.require_execution()

                return await super().prepare(acknowledged, instructions, report_condition=report_condition)

        def reject(failure: ApiFailure) -> Never:
            refused.set()
            raise failure

        session = HeldPreparation()
        delivery = RecordingDelivery()
        (service, hello) = self.service(
            session=session,
            delivery=delivery,
            stopping=stopping,
            execution_stopping=asyncio.Event(),
            new_hello_retry_policy=lambda _api: reject,
        )
        hello.replies = iter((api_reply(receipt()), lost))

        with self.assertRaises(ApiFailure) as raised:
            await asyncio.wait_for(service.serve(), 3)

        self.assertIs(lost, raised.exception.cause)
        self.assertEqual(["prepare", "execute", "retire"], session.events)
        self.assertEqual(1, len(delivery.delivery_outcomes))
        self.assertTrue(service.publisher.withdrawal_required)
        self.assertFalse(service.shutdown_ready)

    @staticmethod
    def hold_withdrawal(hello: Transport, *, until: asyncio.Event) -> asyncio.Event:
        """Signal the empty Hello and withhold its reply until the competing event."""
        withdrawing = asyncio.Event()
        exchange = hello.exchange

        async def delayed_reply(request, **kwargs) -> HttpResponse:
            if not json.loads(request.content)["analysis_offerings"]:
                withdrawing.set()
                await asyncio.wait_for(until.wait(), 2)

            return await exchange(request, **kwargs)

        hello.exchange = delayed_reply
        return withdrawing

    async def test_late_discovery_failure_preserves_the_outstanding_withdrawal(self) -> None:
        """A final feed error must not interrupt the empty Hello or hide its failure."""
        stopping = asyncio.Event()
        failed = asyncio.Event()
        discovery_error = RuntimeError("Last page failed")
        lost = ExchangeFailed("Withdrawal reply lost")
        (service, hello) = self.service(session=LiveSession(), delivery=RecordingDelivery(), stopping=stopping)

        async def last_poll(**_query) -> Never:
            asyncio.current_task().add_done_callback(lambda _task: failed.set())
            stopping.set()
            await withdrawing.wait()
            raise discovery_error

        withdrawing = self.hold_withdrawal(hello, until=failed)
        hello.replies = iter((api_reply(receipt()), lost))
        service.api.jobs = last_poll

        with self.assertRaises(ExceptionGroup) as raised:
            await asyncio.wait_for(service.serve(), timeout=3)

        self.assertIsNotNone(raised.exception.subgroup(lambda error: error is discovery_error))
        self.assertIsNotNone(raised.exception.subgroup(
            lambda error: isinstance(error, ApiFailure) and error.cause is lost
        ))
        self.assertTrue(service.publisher.withdrawal_required)
        self.assertFalse(service.shutdown_ready)

    async def test_cancel_during_withdrawal_after_lost_initial_hello(self) -> None:
        """Join the empty Hello and preserve both startup failure and interruption."""
        release = asyncio.Event()
        (service, hello) = self.service(session=LiveSession(), delivery=RecordingDelivery(), stopping=asyncio.Event())
        lost = ExchangeFailed("Initial Hello reply lost")
        hello.replies = iter((lost, api_reply(receipt())))
        withdrawing = self.hold_withdrawal(hello, until=release)
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(withdrawing.wait(), 2)
            self.assertFalse(service.shutdown_ready)
            task.cancel()
            release.set()

            with self.assertRaises(BaseExceptionGroup) as raised:
                await asyncio.wait_for(task, 3)

            self.assertIsNotNone(raised.exception.subgroup(asyncio.CancelledError))
            self.assertIsNotNone(raised.exception.subgroup(
                lambda error: isinstance(error, ApiFailure) and error.cause is lost
            ))
            self.assertEqual(2, len(hello.calls))
            self.assertTrue(service.shutdown_ready)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_unknown_scientific_failure_never_becomes_a_public_fail(self):
        stopping = asyncio.Event()

        class UnresolvedSession(LiveSession):
            async def execute(self, prepared, *, report_condition):
                self.events.append('execute')
                raise AnalysisOutcomeUnresolved('Scientific connection was lost')

        session = UnresolvedSession()
        delivery = RecordingDelivery()
        (service, _) = self.service(session=session, delivery=delivery, stopping=stopping)

        with self.assertRaises(ExceptionGroup):
            await asyncio.wait_for(service.serve(), timeout=3)

        self.assertEqual(1, session.events.count('execute'))
        self.assertEqual([], delivery.delivery_outcomes)
        retained = service.claims.live_owners()

        self.assertEqual(1, len(retained))
        self.assertTrue(retained[0].shutdown_ready)
        self.assertTrue(service.claims.owns_job(service.scopes['nmr_predict'], 'job:example'))
        self.assertFalse(service.publisher.withdrawal_required)

    async def test_preexisting_stop_does_not_announce_or_start_work(self):
        stopping = asyncio.Event()

        stopping.set()
        session = LiveSession()
        (service, hello) = self.service(session=session, delivery=RecordingDelivery(), stopping=stopping)

        await service.serve()

        self.assertEqual([], session.events)
        self.assertEqual([], hello.calls)

    async def test_stop_on_initial_hello_withdraws_without_starting_discovery_or_watchers(self) -> None:
        """An acceptance callback can stop admission before the first service tasks start."""
        stopping = asyncio.Event()

        (service, hello) = self.service(
            session=LiveSession(),
            delivery=RecordingDelivery(),
            stopping=stopping,
            on_hello_accepted=lambda _receipt: stopping.set(),
        )

        with (
            patch.object(service, "jobs", wraps=service.jobs) as discovery,
            patch.object(service, "watch_worker", wraps=service.watch_worker) as watch_worker,
        ):
            await asyncio.wait_for(service.serve(), timeout=3)

        discovery.assert_not_called()
        watch_worker.assert_not_called()
        (announcement, withdrawal) = hello.calls

        self.assertTrue(json.loads(announcement[0].content)["analysis_offerings"])
        self.assertEqual([], json.loads(withdrawal[0].content)["analysis_offerings"])
        self.assertTrue(service.shutdown_ready)

    async def test_lost_initial_hello_reply_still_withdraws_availability(self):
        stopping = asyncio.Event()
        session = LiveSession()
        (service, hello) = self.service(session=session, delivery=RecordingDelivery(), stopping=stopping)
        hello.replies = iter((ExchangeFailed("Hello reply was lost"), api_reply(receipt())))

        with self.assertRaises(ApiFailure):
            await service.serve()

        self.assertEqual([], session.events)
        self.assertEqual(2, len(hello.calls))
        self.assertEqual([], json.loads(hello.calls[1][0].content)["analysis_offerings"])
        self.assertFalse(service.publisher.withdrawal_required)

    async def test_worker_exit_withdraws_availability(self):
        stopping = asyncio.Event()
        session = LiveSession()
        (service, hello) = self.service(session=session, delivery=RecordingDelivery(), stopping=stopping)

        async def exited(*, wait_seconds):
            return "worker exited"

        async def wait_for_stop():
            await stopping.wait()

        service.offerings[0].host.observe_exit = exited
        service.jobs = wait_for_stop

        with self.assertRaises(RuntimeError):
            await service.serve()

        self.assertEqual([], session.events)
        self.assertEqual([], hello.calls)
        self.assertFalse(service.publisher.withdrawal_required)

    async def test_success_resets_the_callers_hello_retry_policy_for_the_next_outage(self):
        stopping = asyncio.Event()
        delay = 0.001
        (delays, accepted_receipts) = ([], [])

        def retry_policy(actual_api):
            def retry(failure):
                nonlocal delay
                self.assertIs(actual_api, service.publisher.api)
                self.assertTrue(actual_api.can_refresh_hello(failure))
                self.assertTrue(actual_api.retirement_confirmed)
                delays.append(delay)
                (current, delay) = (delay, delay * 2)

                return current

            return retry

        def accepted(receipt):
            nonlocal delay
            accepted_receipts.append(receipt)
            delay = 0.001

        (service, hello) = self.service(
            session=LiveSession(),
            delivery=RecordingDelivery(),
            stopping=stopping,
            new_hello_retry_policy=retry_policy,
            on_hello_accepted=accepted,
        )

        unavailable = api_reply(b'{}', status=503)

        hello.replies = iter(
            (unavailable, unavailable, api_reply(receipt()), unavailable, api_reply(receipt()), api_reply(receipt()))
        )

        try:
            await service.publisher.refresh()
            await service.publisher.refresh()
            self.assertEqual(delays, [0.001, 0.002, 0.001])
            self.assertEqual(len(accepted_receipts), 2)
            self.assertIs(service.publisher.on_accepted, accepted)
        finally:
            await service.publisher.withdraw()
            await service.publisher.retire()
            await service.api.retire(owner=service)


class ConcurrentJobServiceTests(unittest.IsolatedAsyncioTestCase):
    def assert_discovery_waits(self, service, waits, minimums):
        for actual, minimum in zip(waits, minimums, strict=True):
            self.assertGreaterEqual(actual, minimum)
            self.assertLessEqual(actual, minimum + service.policy.feed_seconds / 5)

    def service(
        self,
        *,
        limits,
        preparations,
        kinds=("nmr_predict",) * 3,
        offering_delays=None,
        input_delays=None,
        payloads=None,
    ):
        fixture = JobApi()

        fixture.jobs = {
            f"job:{index}": (kind, b"same input" if payloads is None else payloads[index])
            for (index, kind) in enumerate(kinds)
        }

        stopping = asyncio.Event()
        sessions = []
        deliveries = []
        entered = asyncio.Queue()
        gates = [(asyncio.Event(), asyncio.Event()) for _ in kinds]

        class Session(LiveSession):
            async def prepare(self, *args, **kwargs):
                entered.put_nowait(("prepare", self.index))
                await gates[self.index][0].wait()

                return await super().prepare(*args, **kwargs)

            async def execute(self, *args, **kwargs):
                entered.put_nowait(("execute", self.index))
                await gates[self.index][1].wait()

                return await super().execute(*args, **kwargs)

        def new_session():
            session = Session()
            session.index = len(sessions)

            sessions.append(session)

            return session

        def new_delivery():
            delivery = CausalDelivery()

            deliveries.append(delivery)

            return delivery

        service = job_service(
            offerings=tuple(
                JobOffering(
                    announcement=AnalysisOffering(kind, "Test science"),
                    host=ResidentWorker(),
                    consumer_id="test",
                    generation="one",
                    new_session=new_session,
                    pre_start_delay_seconds=(offering_delays or {}).get(kind),
                    input_pre_start_delay_seconds=(input_delays or {}).get(kind),
                )
                for kind in dict.fromkeys(kinds)
            ),
            limits=limits,
            maximum_preparations=preparations,
            display_name="Test",
            execution_stopping=asyncio.Event(),
            new_api=fixture.new_api,
            new_delivery=new_delivery,
            stopping=stopping,
        )

        return (service, fixture, sessions, deliveries, entered, gates)

    async def test_mixed_input_readiness_scans_past_a_cooled_page_and_transfers_one_verified_read(self):
        restored = [False]
        payloads = tuple(f'prose:{index}'.encode() for index in range(50)) + (b'{"typed":true}',)

        def delay(payload):
            return 30.0 if payload.startswith(b'prose:') and (not (restored[0] and (payload == b'prose:0'))) else 0.0

        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 10000),
            preparations=1,
            kinds=('nmr_predict',) * 51,
            payloads=payloads,
            input_delays={'nmr_predict': delay},
        )

        seed = await service.api.jobs(
            analysis_kind_ref='nmr_predict',
            has_provider_execution_attempt=False,
            limit=100,
            cursor=None,
            owner=service
        )

        cursors = []

        async def jobs(**query):
            self.assertEqual(50, query['limit'])
            cursors.append(query['cursor'])
            selected = seed.jobs[:50] if query['cursor'] is None else seed.jobs[50:]

            return replace(
                seed,
                jobs=tuple(
                    job
                    for job in selected
                    if job.input.job_ref not in fixture.started
                ),
                next_cursor='YQ' if query['cursor'] is None else None,
            )

        service.api.jobs = jobs
        reads = []
        verified = {}

        def observe(client):
            original = client.job_input

            async def read(feed, **options):
                reads.append((feed.job_ref, options.get('owner')))
                result = await original(feed, **options)
                verified[feed.job_ref] = result

                return result

            client.job_input = read

            return client

        original_factory = service.new_api
        service.api = observe(service.api)
        service.new_api = lambda: observe(original_factory())
        task = asyncio.create_task(service.serve())

        try:
            self.assertEqual(('prepare', 0), await asyncio.wait_for(entered.get(), 3))
            self.assertEqual(['job:50'], fixture.started)
            self.assertEqual(1, len(sessions))
            self.assertEqual([None, 'YQ'], cursors[:2])
            self.assertEqual([('job:50', service)], [read for read in reads if read[0] == 'job:50'])
            gates[0][0].set()
            self.assertEqual(('execute', 0), await asyncio.wait_for(entered.get(), 2))
            self.assertIs(verified['job:50'], sessions[0].instructions)
            restored[0] = True

            self.assertEqual(('prepare', 1), await asyncio.wait_for(entered.get(), 3))
            self.assertEqual(['job:50', 'job:0'], fixture.started)
            self.assertGreaterEqual(sum((job == 'job:0') for (job, _owner) in reads), 2)
        finally:
            await self.cleanup(service, task, deliveries, gates)

    async def test_input_read_rechecks_mutable_admission_before_start(self):
        for change in ('stop', 'host', 'ownership', 'capacity'):
            with self.subTest(change=change):
                (service, fixture, sessions, deliveries, entered, gates) = self.service(
                    limits=LiveAttemptLimits(3, 393216, 393216, 30),
                    preparations=1,
                    kinds=('nmr_predict',),
                    input_delays={'nmr_predict': lambda _payload: 0.0},
                )

                original = service.api.job_input

                async def read(feed, **options):
                    result = await original(feed, **options)

                    if change == 'stop':
                        service.stopping.set()
                    elif change == 'host':
                        service.unavailable_hosts[service.offerings[0].host] = RuntimeError('host withdrew')
                    elif change == 'ownership':
                        service.claims.owns_job = lambda *_args: True
                    else:

                        def full(**_kwargs):
                            raise LiveCapacityFull('capacity changed during input read')

                        service.claims.require_capacity = full
                        service.claims.live_owners = lambda: (object(),)

                    return result

                service.api.job_input = read

                async def pause(_seconds):
                    service.stopping.set()

                    return True

                service.pause = pause

                try:
                    await asyncio.wait_for(service._discover(None), 2)
                    self.assertEqual([], fixture.started)
                    self.assertEqual([], sessions)
                finally:
                    await service.api.retire(owner=service)
                    await service.publisher.retire()

    async def test_unconfirmed_phase_updates_do_not_restart_the_service_or_repeat_science(self) -> None:
        """A failed phase notice requires a new active check, never another PUT."""
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 100),
            preparations=1,
            kinds=("first",),
        )
        fixture.next_phase_reply = {
            "preparing": api_reply(b"PRIVATE preparing receipt", status=503),
            "running": api_reply(b"PRIVATE running receipt", status=503),
        }
        (prepare, execute) = gates[0]
        prepare.set()
        execute.set()

        with self.assertLogs("provider_core.job_service.recovery", level="WARNING") as reported:
            task = asyncio.create_task(service.serve())
            try:
                async with asyncio.timeout(2):
                    await entered.get()
                    await deliveries[0].wait_for_offers(1)
                    deliveries[0].answer("accepted")
                    await deliveries[0].accepted.wait()
            finally:
                await self.cleanup(service, task, deliveries, gates)

        self.assertEqual(["job:0"], fixture.started)
        self.assertEqual(["preparing", "running"], fixture.phase_updates)
        self.assertEqual(["prepare", "execute", "retire"], sessions[0].events)
        self.assertEqual(1, len(deliveries[0].offers))
        self.assertFalse(service.claims.live_owners())
        self.assertTrue(service.shutdown_ready)

        for phase, notice in zip(fixture.phase_updates, reported.output, strict=True):
            self.assertIn(phase, notice)
            self.assertIn("503", notice)
            self.assertNotIn("PRIVATE", notice)

    async def test_input_outage_after_start_rechecks_permission_before_retrying_the_read(self) -> None:
        """Cancellation during backoff revokes the Attempt before the next input GET."""
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                (service, fixture, sessions, deliveries, entered, gates) = self.service(
                    limits=LiveAttemptLimits(3, 393216, 393216, 100),
                    preparations=1,
                    kinds=("first",),
                )
                fixture.next_input_reply["job:0"] = api_reply(b"PRIVATE", status=503)
                retries = []
                recovered = []
                retry_started = asyncio.Event()

                def retry(attempt, failure, seconds):
                    self.assertGreater(seconds, 0)
                    self.assertEqual("read Job input", failure.operation)
                    retries.append((attempt, failure))

                    if cancel:
                        fixture.cancelled_jobs.add("job:0")

                    retry_started.set()

                service.observation_recovery = replace(
                    service.observation_recovery,
                    on_retry=retry,
                    on_recovered=lambda attempt, failure: recovered.append((attempt, failure)),
                )
                for prepare, execute in gates:
                    prepare.set()
                    execute.set()

                task = asyncio.create_task(service.serve())
                try:
                    async with asyncio.timeout(2):
                        await retry_started.wait()
                        await sessions[0].retiring.wait()

                        if not cancel:
                            await deliveries[0].wait_for_offers(1)
                            deliveries[0].answer("accepted")
                finally:
                    service.stopping.set()
                    await asyncio.wait_for(task, 3)

                self.assertEqual(["job:0"], fixture.started)
                self.assertEqual(1, len(retries))
                self.assertEqual([] if cancel else retries, recovered)
                self.assertEqual([("job:0", True)] * (1 if cancel else 2), fixture.input_reads)
                self.assertEqual(["retire"] if cancel else ["prepare", "execute", "retire"], sessions[0].events)
                self.assertEqual(0 if cancel else 1, len(deliveries[0].offers))
                self.assertFalse(service.claims.live_owners())
                self.assertTrue(service.shutdown_ready)

    async def test_input_and_feed_outages_keep_independent_evidence_through_shutdown(self) -> None:
        """A feed recovery says nothing about a deferred input or a future START."""
        (service, fixture, sessions, _, _, _) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 100),
            preparations=1,
            kinds=("nmr_predict",),
            input_delays={"nmr_predict": lambda _payload: 0.0},
        )
        selected = api_reply(json.dumps(page() | {"next_cursor": None}).encode())
        busy = api_reply(b"PRIVATE", status=503)
        limited = api_reply(b"PRIVATE", status=429, headers=((b"retry-after", b"3600"),))
        replies = Transport(selected, busy, busy, selected, limited)
        service.api = api(replies, "https://api.example")
        waits = []
        blocked = asyncio.Event()
        original_pause = service.pause

        async def pause(seconds: float) -> bool:
            self.assertTrue(service.api.retirement_confirmed)
            waits.append(seconds)

            if seconds >= 3600:
                blocked.set()

                return await original_pause(seconds)

            return False

        service.pause = pause

        with self.assertLogs("provider_core.job_service.recovery", level="INFO") as reported:
            task = asyncio.create_task(service.serve())
            try:
                await asyncio.wait_for(blocked.wait(), 2)
            finally:
                service.stopping.set()
                await asyncio.wait_for(task, 2)

        interval = service.policy.feed_seconds
        self.assert_discovery_waits(service, waits, (interval, interval, 3600))
        self.assertEqual(5, len(replies.calls))
        self.assertEqual(["WARNING", "WARNING", "INFO", "WARNING"], [r.levelname for r in reported.records])
        self.assertIn("Job discovery recovered", reported.output[2])
        self.assertIn(json.loads(reported.output[1].split("diagnostic=", 1)[1])["diagnostic_ref"], reported.output[2])
        self.assertIn("consecutive failures 2", reported.output[3])
        self.assertNotIn("PRIVATE", "".join(reported.output))
        self.assertFalse(fixture.started)
        self.assertFalse(sessions)
        self.assertFalse(service.claims.live_owners())
        self.assertTrue(service.shutdown_ready)

    async def test_deferred_input_respects_retry_after_and_allows_the_page_tail_to_start(self) -> None:
        """Rediscover the deferred Job without holding a claim or rereading verified input."""
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 100),
            preparations=2,
            kinds=("first", "first"),
            input_delays={"first": lambda _payload: 0.0},
        )
        headers = (*response_headers(status=503, request_id=b"request:test"), (b"retry-after", b"17"))
        fixture.next_input_reply["job:0"] = api_reply(b"PRIVATE", status=503, headers=headers)
        pause = service.pause
        waits = []

        async def interruptible_pause(seconds: float) -> bool:
            if waits:
                return await pause(seconds)

            self.assertTrue(service.api.retirement_confirmed)
            self.assertFalse(fixture.started)
            self.assertFalse(service.claims.live_owners())
            waits.append(seconds)

            return False

        service.pause = interruptible_pause

        with self.assertLogs("provider_core.job_service.recovery", level="INFO") as reported:
            task = asyncio.create_task(service.serve())
            try:
                for _ in gates:
                    await asyncio.wait_for(entered.get(), 2)

                self.assert_discovery_waits(service, waits, [17])
                self.assertEqual(["job:1", "job:0"], fixture.started)
                self.assertEqual([("job:0", False), ("job:1", False), ("job:0", False)], fixture.input_reads)
                self.assertEqual(2, len(sessions))
            finally:
                await self.cleanup(service, task, deliveries, gates)

        self.assertIn("Job input", reported.output[0])
        self.assertIn("One Job input read succeeded", reported.output[1])
        self.assertNotIn("job:0", reported.output[1])
        self.assertNotIn("PRIVATE", "".join(reported.output))
        self.assertFalse(service.claims.live_owners())
        self.assertTrue(service.shutdown_ready)

    async def test_input_admission_skips_only_the_exact_public_not_found_refusal(self):
        for code in ('resource_not_found', 'provider_job_not_found'):
            with self.subTest(code=code):
                (service, fixture, sessions, deliveries, entered, gates) = self.service(
                    limits=LiveAttemptLimits(3, 393216, 393216, 100),
                    preparations=1,
                    kinds=('nmr_predict',),
                    input_delays={'nmr_predict': lambda _payload: 0.0},
                )

                feed = page()
                feed['next_cursor'] = None

                problem = (
                    json
                    .dumps(
                        {
                            'type': 'urn:nmr-api:problem:not-found',
                            'title': 'Not found',
                            'status': 404,
                            'instance': 'urn:nmr-api:request:test',
                            'request_id': 'request:test',
                            'code': code,
                            'detail': 'private refusal',
                        }
                    )
                    .encode()
                )

                transport = Transport(api_reply(json.dumps(feed).encode()), api_reply(problem, status=404))
                service.api = api(transport, 'https://api.example')

                async def pause(_seconds):
                    service.stopping.set()

                    return True

                service.pause = pause

                try:
                    if code == 'resource_not_found':
                        await service._discover(None)
                    else:
                        with self.assertRaises(ApiFailure) as caught:
                            await service._discover(None)

                        self.assertIs(service.api.last_failure, caught.exception)

                    self.assertEqual([], fixture.started)
                    self.assertEqual([], sessions)
                    self.assertEqual(2, len(transport.calls))
                    self.assertTrue(service.api.retirement_confirmed)
                finally:
                    await service.api.retire(owner=service)
                    await service.publisher.retire()

    async def test_cancelled_input_read_keeps_service_until_original_transport_retires(self):
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 100),
            preparations=1,
            kinds=('nmr_predict',),
            input_delays={'nmr_predict': lambda _payload: 0.0},
        )

        original_transport = service.api._transport
        (reading, retiring, release) = (asyncio.Event(), asyncio.Event(), asyncio.Event())

        class HeldInput(Transport):
            async def exchange(self, request, *, maximum_bytes, owner=None):
                if b'/input?' in request.url.raw_path:
                    self.pending_owner = owner
                    self.retirement_confirmed = False

                    reading.set()
                    await asyncio.Event().wait()

                return await original_transport.exchange(request, maximum_bytes=maximum_bytes, owner=owner)

            async def retire(self, *, owner=None):
                if not self.retirement_confirmed:
                    self_test.assertIs(service, owner)
                    retiring.set()
                    await release.wait()

                await super().retire(owner=owner)

        self_test = self
        service.api = api(HeldInput(), 'https://api.example')
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(reading.wait(), 2)
            task.cancel()
            await asyncio.wait_for(retiring.wait(), 2)
            self.assertFalse(task.done())
            self.assertFalse(service.shutdown_ready)
            self.assertIs(service, service.api.pending_owner)
            self.assertEqual([], fixture.started)
            release.set()

            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)

            self.assertTrue(service.api.retirement_confirmed)
            self.assertTrue(service.shutdown_ready)
        finally:
            release.set()
            service.stopping.set()

            if not task.done():
                task.cancel()

            await asyncio.gather(task, return_exceptions=True)

    async def test_input_readiness_failure_preserves_cause_without_start(self):
        cause = RuntimeError('input-specific readiness failed')

        def readiness(_payload):
            raise cause

        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 100),
            preparations=1,
            kinds=('nmr_predict',),
            input_delays={'nmr_predict': readiness},
        )

        with self.assertRaises(BaseExceptionGroup) as caught:
            await service.serve()

        self.assertIsNotNone(caught.exception.subgroup(lambda error: error is cause))
        self.assertEqual([], fixture.started)
        self.assertEqual([], sessions)
        self.assertTrue(service.shutdown_ready)

    async def test_discovery_backoff_paces_all_offerings_without_starving_later_reads(self) -> None:
        """Each failed request defers the next GET, even across cursor wrap."""
        (service, _, sessions, _, _, _) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("first", "second", "third"),
        )

        def empty(kind: str) -> HttpResponse:
            feed = page() | {"analysis_kind_ref": kind, "jobs": [], "next_cursor": None}

            return api_reply(json.dumps(feed).encode())

        busy = api_reply(b"{}", status=503, headers=((b"retry-after", b"7"),))
        limited = api_reply(b"{}", status=429, headers=((b"retry-after", b"11"),))
        replies = Transport(
            busy, limited, empty("third"),
            empty("first"), api_reply(b"{}", status=503), empty("third"),
            empty("first"), empty("second"), empty("third"),
        )
        service.api = api(replies, "https://api.example")
        waits = []

        async def pause(seconds: float) -> bool:
            self.assertTrue(service.api.retirement_confirmed)
            waits.append((len(replies.calls), seconds))

            if len(replies.calls) == 9:
                service.stopping.set()

            return service.stopping.is_set()

        service.pause = pause

        # Alternate the two ends of the jitter range across retries and normal polling.
        samples = iter((1, 0, 0, 1))

        def draw(low, high):
            return (low, high)[next(samples)]

        with (
            patch("provider_core.job_service.uniform", new=draw),
            self.assertLogs("provider_core.job_service", level="INFO") as reported,
        ):
            await asyncio.wait_for(service.serve(), 2)

        interval = service.policy.feed_seconds
        extra = interval / 5
        self.assertEqual([(1, 7 + extra), (2, 11), (5, interval), (9, interval + extra)], waits)
        warnings = [line for line in reported.output if "Job discovery will retry" in line]
        recovered = [line for line in reported.output if "Job discovery recovered" in line]

        self.assertEqual(3, len(warnings))
        self.assertEqual(2, len(recovered))

        for ordinal, warning, recovery in zip((1, 2), (warnings[0], warnings[2]), recovered, strict=True):
            diagnostic = json.loads(warning.split("diagnostic=", 1)[1])

            self.assertIn(f"offering {ordinal}", warning)
            self.assertIn(f"offering {ordinal}", recovery)
            self.assertIn(diagnostic["diagnostic_ref"], recovery)

        self.assertFalse(sessions)
        self.assertTrue(service.shutdown_ready)

    async def test_discovery_reports_changed_refusals_and_links_the_last_visible_warning(self) -> None:
        """Count every retry, but keep long identical outages quiet between reminders."""
        (service, _, sessions, _, _, _) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("first",),
        )
        busy = api_reply(b"PRIVATE", status=503)
        limited = api_reply(b"PRIVATE", status=429, headers=((b"retry-after", b"11"),))
        empty = api_reply(json.dumps(page() | {"analysis_kind_ref": "first", "jobs": [], "next_cursor": None}).encode())
        script = [busy] * 5 + [limited] * 4 + [empty, busy, empty]
        replies = Transport(*script)
        service.api = api(replies, "https://api.example")
        waits = []

        async def pause(seconds: float) -> bool:
            waits.append(seconds)

            if len(replies.calls) == len(script):
                service.stopping.set()

            return service.stopping.is_set()

        service.pause = pause

        with self.assertLogs("provider_core.job_service.recovery", level="INFO") as reported:
            await asyncio.wait_for(service.serve(), 2)

        interval = service.policy.feed_seconds
        self.assert_discovery_waits(service, waits, [interval] * 5 + [11] * 4 + [interval] * 3)
        self.assertEqual(["WARNING"] * 5 + ["INFO", "WARNING", "INFO"], [r.levelname for r in reported.records])

        for count, warning in zip((1, 2, 4, 6, 8, 1), (*reported.output[:5], reported.output[6]), strict=True):
            self.assertIn(f"consecutive failures {count}", warning)

        for index, count in ((5, 9), (7, 1)):
            diagnostic = json.loads(reported.output[index - 1].split("diagnostic=", 1)[1])
            self.assertIn(diagnostic["diagnostic_ref"], reported.output[index])
            self.assertIn(f"consecutive failures {count}", reported.output[index])

        self.assertNotIn("PRIVATE", "".join(reported.output))
        self.assertFalse(sessions)
        self.assertTrue(service.shutdown_ready)

    async def test_failed_page_keeps_cursor_while_another_offering_runs_once(self) -> None:
        """Stop during backoff must still drain the independently admitted Attempt."""
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("failed", "ready"),
        )
        service.cursors["failed"] = "YQ"
        poll = service.api.jobs
        failed_reads = []
        waiting = asyncio.Event()
        clock = asyncio.get_running_loop()

        async def intermittent(**request):
            fixture.unavailable = request["analysis_kind_ref"] == "failed"

            if fixture.unavailable:
                self.assertEqual("YQ", request["cursor"])
                failed_reads.append(clock.time())

                if len(failed_reads) == 3:
                    waiting.set()

            return await poll(**request)

        service.api.jobs = intermittent

        with self.assertLogs("provider_core.job_service", level="INFO") as reported:
            task = asyncio.create_task(service.serve())

            try:
                await asyncio.wait_for(waiting.wait(), 2)
                self.assertEqual(("prepare", 0), await asyncio.wait_for(entered.get(), 2))
                self.assertEqual(["job:1"], fixture.started)
                self.assertGreaterEqual(failed_reads[2] - failed_reads[0], 2 * service.policy.feed_seconds)
            finally:
                await self.cleanup(service, task, deliveries, gates)

        self.assertFalse(any("Job discovery recovered" in line for line in reported.output))
        self.assertEqual(1, len(sessions))
        self.assertEqual((), service.claims.live_owners())
        self.assertTrue(service.shutdown_ready)

    async def test_stop_during_empty_page_prevents_polling_another_offering(self):
        (service, fixture, sessions, _, _, _) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("first", "second"),
        )
        fixture.jobs.clear()
        poll = service.api.jobs

        async def stop_after_page(**request):
            page = await poll(**request)
            service.stopping.set()

            return page

        service.api.jobs = stop_after_page
        await asyncio.wait_for(service.serve(), 2)

        self.assertEqual("first", fixture.feed_requests.get_nowait())
        self.assertTrue(fixture.feed_requests.empty())
        self.assertFalse(sessions)
        self.assertTrue(service.shutdown_ready)
        self.assertEqual([], fixture.announcements[-1])

    async def test_cooled_offering_does_not_block_ready_offering_and_resumes(self):
        cooldown = [30.0]

        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("cooled", "ready"),
            offering_delays={"cooled": lambda: cooldown[0]},
        )

        task = asyncio.create_task(service.serve())

        try:
            self.assertEqual(("prepare", 0), await asyncio.wait_for(entered.get(), 2))
            self.assertEqual(["job:1"], fixture.started)
            self.assertEqual("ready", fixture.feed_requests.get_nowait())

            while not fixture.feed_requests.empty():
                self.assertEqual("ready", fixture.feed_requests.get_nowait())

            cooldown[0] = 0.0

            gates[0][0].set()
            resumed = [await asyncio.wait_for(entered.get(), 2) for _ in range(2)]

            self.assertCountEqual([("execute", 0), ("prepare", 1)], resumed)
            self.assertEqual(["job:1", "job:0"], fixture.started)
        finally:
            await self.cleanup(service, task, deliveries, gates)

    async def test_offering_cooldown_after_fetch_revisits_unstarted_page_tail(self):
        cooldown = [0.0]

        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            offering_delays={"nmr_predict": lambda: cooldown[0]},
        )

        original_jobs = service.api.jobs
        fetched = asyncio.Event()
        cursors = []

        async def jobs(**query):
            result = await original_jobs(**query)

            cursors.append(query['cursor'])

            if query['cursor'] is None:
                result = replace(
                    result,
                    jobs=tuple(
                        job
                        for job in result.jobs
                        if job.input.job_ref == 'job:0'
                    ),
                    next_cursor='YQ'
                )
            else:
                self.assertEqual('YQ', query['cursor'])

                result = replace(
                    result,
                    jobs=tuple(
                        job
                        for job in result.jobs
                        if job.input.job_ref != 'job:0'
                    ),
                    next_cursor=None
                )

            if not fetched.is_set():
                cooldown[0] = 30.0

                fetched.set()

            return result

        service.api.jobs = jobs
        paused = asyncio.Event()
        release = asyncio.Event()
        original_pause = service.pause

        async def pause(seconds):
            if fetched.is_set() and cooldown[0]:
                paused.set()
                await release.wait()

                return service.stopping.is_set()

            return await original_pause(seconds)

        service.pause = pause
        task = asyncio.create_task(service.serve())

        try:
            await asyncio.wait_for(paused.wait(), 2)
            self.assertEqual([], fixture.started)
            self.assertEqual(0, len(sessions))
            cooldown[0] = 0.0

            release.set()
            resumed = []

            for _ in range(6):
                (phase, index) = await asyncio.wait_for(entered.get(), 2)

                resumed.append((phase, index))

                if phase == 'prepare':
                    gates[index][0].set()

            self.assertCountEqual(
                [
                    (phase, index)
                    for index in range(3)
                    for phase in ('prepare', 'execute')
                ],
                resumed,
            )

            self.assertEqual(["job:1", "job:2", "job:0"], fixture.started)
            self.assertEqual([None, 'YQ', None], cursors[:3])
        finally:
            release.set()
            await self.cleanup(service, task, deliveries, gates)

    async def test_all_cooled_offerings_pause_even_with_unfinished_feed_cursors(self):
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            offering_delays={"nmr_predict": lambda: 30.0},
        )

        service.cursors['nmr_predict'] = 'YQ'

        async def pause(seconds):
            self.assert_discovery_waits(service, [seconds], [service.policy.feed_seconds])
            service.stopping.set()

            return True

        service.pause = AsyncMock(side_effect=pause)

        await asyncio.wait_for(service._discover(None), 2)
        service.pause.assert_awaited_once()
        self.assertTrue(fixture.feed_requests.empty())
        self.assertEqual([], fixture.started)
        self.assertEqual('YQ', service.cursors['nmr_predict'])

    async def test_offering_readiness_failure_preserves_cause_and_retires_service(self):
        cause = RuntimeError('offering readiness source failed')

        def readiness():
            raise cause

        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            offering_delays={"nmr_predict": readiness},
        )

        with self.assertRaises(BaseExceptionGroup) as caught:
            await service.serve()

        self.assertIsNotNone(caught.exception.subgroup(lambda error: error is cause))
        self.assertEqual([], fixture.started)
        self.assertEqual((), service.claims.live_owners())
        self.assertTrue(service.api.retirement_confirmed)
        self.assertTrue(service.publisher.retirement_confirmed)
        self.assertTrue(service.shutdown_ready)

    async def cleanup(self, service, task, deliveries, gates):
        service.stopping.set()

        for (prepare, execute) in gates:
            prepare.set()
            execute.set()

        for delivery in deliveries:
            delivery.release_for_teardown()

        await asyncio.wait_for(task, timeout=3)

    async def test_progress_during_science_and_delivery_waits(self):
        (service, fixture, sessions, deliveries, entered, gates) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=2,
        )

        task = asyncio.create_task(service.serve())

        self.addAsyncCleanup(self.cleanup, service, task, deliveries, gates)
        self.assertEqual(("prepare", 0), await asyncio.wait_for(entered.get(), 2))
        self.assertEqual(("prepare", 1), await asyncio.wait_for(entered.get(), 2))
        self.assertEqual(3, len(service.claims.live_owners()))
        gates[0][0].set()
        events = {await asyncio.wait_for(entered.get(), 2), await asyncio.wait_for(entered.get(), 2)}

        self.assertEqual({("execute", 0), ("prepare", 2)}, events)
        gates[1][0].set()
        self.assertEqual(("execute", 1), await asyncio.wait_for(entered.get(), 2))

        # Job 1 reaches delivery while Job 0 still owns blocked science.
        gates[1][1].set()

        await asyncio.wait_for(deliveries[1].wait_for_offers(1), 2)
        self.assertFalse(gates[0][1].is_set())
        gates[0][1].set()
        await asyncio.wait_for(deliveries[0].wait_for_offers(1), 2)
        gates[2][0].set()
        self.assertEqual(("execute", 2), await asyncio.wait_for(entered.get(), 2))
        gates[2][1].set()
        await asyncio.wait_for(deliveries[2].wait_for_offers(1), 2)
        self.assertEqual(3, len(service.claims.live_owners()))
        self.assertEqual(["job:0", "job:1", "job:2"], fixture.started)

        for delivery in deliveries:
            delivery.answer("accepted")

        service.stopping.set()
        await asyncio.wait_for(task, 3)
        self.assertEqual((), service.claims.live_owners())
        self.assertTrue(all((session.events == ["prepare", "execute", "retire"]) for session in sessions))

    def service_with_lost_host(
        self,
        limits: LiveAttemptLimits,
        *,
        lost_input: bytes,
        fitting_input: bytes,
    ) -> tuple[JobService, JobApi, list[RecordingDelivery]]:
        """Leave a passive claim on a withdrawn host after the first calculation."""

        (service, fixture, _, _, _, _) = self.service(
            limits=limits,
            preparations=1,
            kinds=("lost", "healthy", "healthy"),
            payloads=(lost_input, b"0123456789", fitting_input),
            input_delays={"healthy": lambda _payload: 0.0},
        )

        lost_session = LiveSession()
        lost_session.execute = AsyncMock(side_effect=AnalysisOutcomeUnresolved("Scientific completion is unknown"))
        (lost, healthy) = service.offerings
        service.offerings = (replace(lost, new_session=lambda: lost_session), replace(healthy, new_session=LiveSession))

        return (service, fixture, self.stop_after_delivery(service))

    @staticmethod
    def stop_after_delivery(service: JobService) -> list[RecordingDelivery]:
        """Stop a multi-host service on the first delivery acknowledgement."""

        service.host_failure_policy = HostFailurePolicy.WITHDRAW
        deliveries = []

        def new_delivery() -> RecordingDelivery:
            delivery = RecordingDelivery()
            delivery.accepted = service.stopping

            deliveries.append(delivery)

            return delivery

        service.new_delivery = new_delivery

        return deliveries

    async def test_held_input_leaves_the_rest_of_the_page_available(self) -> None:
        """Leave a blocked Job untouched and finish the next fitting Job."""

        for (lost_bytes, fitting_input) in ((65530, b"fits"), (65535, b"x")):
            with self.subTest(lost_bytes=lost_bytes):
                (service, fixture, deliveries) = self.service_with_lost_host(
                    LiveAttemptLimits(2, 262144, 262144, 65536),
                    lost_input=b"x" * lost_bytes,
                    fitting_input=fitting_input,
                )

                with self.assertRaises(ControllerFailed) as original:
                    await asyncio.wait_for(service.serve(), 2)

                self.assertEqual(["job:0", "job:2"], fixture.started)
                self.assertEqual([("job:0", True), ("job:2", False)], fixture.input_reads)
                self.assertEqual(["job:2"], [report.job_ref for delivery in deliveries for report in delivery.delivery_outcomes])

                (held,) = service.claims.live_owners()

                self.assertIs(held.last_failure, original.exception)
                self.assertTrue(service.claims.owns_job(service.scopes["lost"], "job:0"))
                self.assertTrue(service.shutdown_ready)

    async def test_held_capacity_exhaustion_withdraws_even_without_another_job(self) -> None:
        """Stop advertising when the hold alone consumes the entire budget."""

        for (field, limits) in (
            ("maximum_attempts", LiveAttemptLimits(1, 262144, 262144, 30)),
            ("maximum_control_bytes", LiveAttemptLimits(2, 131072, 262144, 30)),
            ("maximum_pending_terminal_bytes", LiveAttemptLimits(2, 262144, 131072, 30)),
            ("maximum_input_bytes", LiveAttemptLimits(2, 262144, 262144, 10)),
        ):
            with self.subTest(limits=limits):
                (service, fixture, deliveries) = self.service_with_lost_host(
                    limits,
                    lost_input=b"x" * 10,
                    fitting_input=b"fits",
                )

                fixture.jobs = {"job:0": fixture.jobs["job:0"]}

                with self.assertLogs("provider_core.job_service.recovery") as notices, self.assertRaises(ControllerFailed) as original:
                    await asyncio.wait_for(service.serve(), 2)

                self.assertIn(field, notices.output[0])
                self.assertIsInstance(original.exception.cause.cause, AnalysisOutcomeUnresolved)
                self.assertEqual(["job:0"], fixture.started)
                self.assertFalse(any(delivery.delivery_outcomes for delivery in deliveries))
                self.assertEqual([], fixture.announcements[-1])
                self.assertTrue(service.shutdown_ready)

    async def test_two_holds_during_a_feed_read_leave_only_the_fitting_offering(self) -> None:
        """Reject a late page without restoring its cursor or using the remaining budget."""

        (service, fixture, _, _, _, _) = self.service(
            limits=LiveAttemptLimits(3, 393216, 393216, 30),
            preparations=1,
            kinds=("first", "second", "large", "small"),
        )

        (reading, withdrawn) = (asyncio.Event(), asyncio.Event())

        async def unresolved(*_args: object, **_kwargs: object) -> None:
            await reading.wait()

            raise AnalysisOutcomeUnresolved("Unconfirmed calculation")

        def lost_session() -> LiveSession:
            session = LiveSession()
            session.execute = unresolved

            return session

        (first, second, large, small) = service.offerings

        service.offerings = (
            replace(first, new_session=lost_session),
            replace(second, new_session=lost_session),
            replace(large, maximum_terminal_bytes=262144),
            replace(small, new_session=LiveSession),
        )

        deliveries = self.stop_after_delivery(service)
        poll = service.api.jobs

        def published(_receipt: object) -> None:
            if [item["analysis_kind_ref"] for item in fixture.announcements[-1]] == ["small"]:
                withdrawn.set()

        async def jobs(**query: object) -> JobPage:
            result = await poll(**query)

            if query["analysis_kind_ref"] == "large":
                reading.set()
                await withdrawn.wait()

                return replace(result, next_cursor="YQ")

            return result

        service.api.jobs = jobs
        service.publisher.on_accepted = published

        with self.assertRaises(ExceptionGroup) as original:
            await asyncio.wait_for(service.serve(), 2)

        self.assertEqual(["job:0", "job:1", "job:3"], fixture.started)
        self.assertEqual(["job:3"], [report.job_ref for delivery in deliveries for report in delivery.delivery_outcomes])
        self.assertIsNone(service.cursors["large"])
        self.assertCountEqual([owner.last_failure for owner in service.claims.live_owners()], original.exception.exceptions)
        self.assertTrue(service.shutdown_ready)

    async def test_each_capacity_limit_keeps_page_tail_until_owner_releases(self):
        for limits in (
            LiveAttemptLimits(1, 393216, 393216, 30),
            LiveAttemptLimits(3, 131072, 393216, 30),
            LiveAttemptLimits(3, 393216, 131072, 30),
            LiveAttemptLimits(3, 393216, 393216, 10),
        ):
            with self.subTest(limits=limits):
                (service, fixture, sessions, deliveries, entered, gates) = self.service(limits=limits, preparations=1)
                task = asyncio.create_task(service.serve())

                try:
                    for index in range(3):
                        self.assertEqual(("prepare", index), await asyncio.wait_for(entered.get(), 2))
                        self.assertEqual(index + 1, len(sessions))
                        self.assertEqual(1, len(service.claims.live_owners()))
                        self.assertEqual(1, fixture.feed_requests.qsize())
                        gates[index][0].set()
                        self.assertEqual(("execute", index), await asyncio.wait_for(entered.get(), 2))
                        gates[index][1].set()
                        await asyncio.wait_for(deliveries[index].wait_for_offers(1), 2)
                        deliveries[index].answer("accepted")

                    service.stopping.set()
                    await asyncio.wait_for(task, 3)
                    self.assertEqual(["job:0", "job:1", "job:2"], fixture.started)
                finally:
                    await self.cleanup(service, task, deliveries, gates)
