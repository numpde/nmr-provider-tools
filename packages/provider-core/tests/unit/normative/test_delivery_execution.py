"""Scientific acceptance transfers bytes while native cleanup proceeds independently."""

import asyncio
import errno
import json
import unittest
from unittest.mock import Mock

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot
from provider_core.chat_errors import ChatFailed
from provider_core.conversation_errors import ConversationFailed
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings, capture_diagnostic
from provider_core.interpreter import InterpretationFailed
from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import TerminalOperation
from provider_core.delivery_store import DeliveryFull
from provider_core.diagnostics import failure_evidence
from provider_core.execution import ExecutionFailed
from provider_core.ownership import OwnershipRefused
from provider_core.producer_checkpoint import DeliveryAcceptedCheckpoint, EnteredCheckpoint, EvidenceDigest
from tests.fakes.api import Transport, api, reply
from tests.fakes.attempts import observation, progress_response
from tests.fakes.checkpoint_execution import CheckpointSession, RecordingDelivery, live_attempt
from tests.fakes.execution import live_executor
from tests.fakes.job_input import response
from tests.fakes.outcomes import FailureCode


def success_transport():
    return Transport(
        reply(observation()),
        reply(response()),
        reply(progress_response()),
        reply(observation()),
        reply(progress_response(phase="running")),
        reply(observation()),
        reply(observation())
    )


def executor_at(store, acknowledged, claim, session, delivery):
    return live_executor(
        api(success_transport(), store.scope.api_origin),
        store,
        claim,
        session,
        delivery=delivery,
        on_delivery_retry=Mock(),
        allowed_job_states=frozenset({"open"}),
        delivery_retry_initial_seconds=0.01,
        delivery_retry_max_seconds=0.04,
        poll_seconds=0.01,
        task_settle_seconds=1
    )


class FullUntilReleased(RecordingDelivery):
    def __init__(self):
        super().__init__()
        (self.full_seen, self.release) = (asyncio.Event(), asyncio.Event())
        self.attempted = []

    async def submit(self, item):
        self.attempted.append(item.body)

        if not self.release.is_set():
            self.full_seen.set()
            raise DeliveryFull("Delivery capacity is full.")

        return await super().submit(item)


class DeliveryExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_advice_is_delivered_once_with_source_and_diagnostic_identity(self) -> None:
        """Keep provider and input facts when the summary already carries the service advice."""

        for (wrapped, with_source, capture) in (
            (False, False, None),
            (False, True, None),
            (True, True, None),
            (True, True, capture_diagnostic),
        ):
            (store, acknowledged, claim) = await live_attempt()
            (session, delivery) = (CheckpointSession(store), RecordingDelivery())
            reporting = ReportingSettings.from_config({
                "diagnostics": {"job": ["public", "input", "external"]}, "logging": {"level": "INFO"},
            })
            source = AttemptDiagnostic(acknowledged, DiagnosticSnapshot.from_message("One spectrum."), reporting=reporting)
            rejected = ChatFailed("invalid_tool_carrier", "PRIVATE-REPLY")
            failed = InterpretationFailed(((1, ConversationFailed("No successor", cause=rejected)),), ())
            failure = failed

            if wrapped:
                failure = DiagnosticError("Could not select the requested region.")
                failure.__cause__ = failed

            session.preparation = AnalysisFailure(
                code=FailureCode.INTERPRETER_FAILED,
                message="Prediction did not run." if capture is None else "Check the input.",
                error=failure,
                capture=capture,
                service_context="Prediction did not run." if capture is not None else None,
                reporting=reporting,
                input_diagnostics=(source,) if with_source else (),
            )
            await executor_at(store, acknowledged, claim, session, delivery).run(acknowledged)
            claim.release(owner=claim.lifecycle_owner)

            (delivered,) = delivery.delivery_outcomes
            body = json.loads(delivered.body)
            diagnostic_ref = session.preparation.error.occurrence
            expected = [f"{failed.job_advice} Prediction did not run." if wrapped else failed.job_advice]

            if with_source:
                expected.append("One spectrum.")

            if wrapped:
                expected.append("Could not select the requested region.")

            self.assertEqual([*expected, f"{diagnostic_ref=}"], body["failure_message"].splitlines())
            self.assertIn("ChatFailed", {node["error_type"] for node in body["failure_diagnostic"]["nodes"]})
            self.assertNotIn(b"PRIVATE-REPLY", delivered.body)
            self.assertIn(b"failed_model_visits", session.preparation.evidence.content)

    async def test_success_transfers_exact_result_and_retains_only_compact_acceptance(self):
        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (CheckpointSession(store), RecordingDelivery())
        executor = executor_at(store, acknowledged, claim, session, delivery)

        self.assertFalse(executor.delivery_accepted)
        accepted = await executor.run(acknowledged)

        self.assertTrue(executor.delivery_accepted)
        self.assertIs(type(accepted), DeliveryAcceptedCheckpoint)
        self.assertIs(type(session.events[1][1]), EnteredCheckpoint)
        self.assertEqual(session.events[1][1].prepared, EvidenceDigest.from_evidence(session.handle.identity))
        self.assertEqual([event[0] for event in session.events], ["prepare", "execute", "retire"])
        self.assertEqual(len(delivery.delivery_outcomes), 1)
        self.assertEqual(delivery.delivery_outcomes[0].body_sha256, accepted.selection.body_sha256)
        self.assertEqual(store.records, (accepted,))
        self.assertIsNone(executor._outcome)
        self.assertIsNone(executor._delivery_outcome)
        self.assertTrue(executor.retirement_confirmed)
        claim.release(owner=claim.lifecycle_owner)


    async def test_full_queue_paces_the_same_body_while_cleanup_runs(self):
        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (CheckpointSession(store), FullUntilReleased())
        executor = executor_at(store, acknowledged, claim, session, delivery)
        task = asyncio.create_task(executor.run(acknowledged))

        try:
            await asyncio.wait_for(delivery.full_seen.wait(), 1)
            await asyncio.wait_for(session.retirement_started.wait(), 1)
            self.assertFalse(task.done())
            delivery.release.set()
            await asyncio.wait_for(task, 1)
            self.assertGreaterEqual(len(delivery.attempted), 2)
            self.assertEqual(set(delivery.attempted), {delivery.delivery_outcomes[0].body})
            self.assertEqual([event[0] for event in session.events].count("execute"), 1)
            self.assertGreaterEqual(executor._on_delivery_retry.call_count, 1)
            claim.release(owner=claim.lifecycle_owner)
        finally:
            delivery.release.set()

            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_cleanup_failure_keeps_relay_acceptance_without_another_submission(self):
        (store, acknowledged, claim) = await live_attempt()
        delivery = RecordingDelivery()

        class FailAfterAcceptance(CheckpointSession):
            async def retire(self):
                await delivery.accepted.wait()
                await super().retire()

        session = FailAfterAcceptance(store)
        session.retirement_failure = OSError("native cleanup failed")
        executor = executor_at(store, acknowledged, claim, session, delivery)

        with self.assertRaises(ExecutionFailed) as failed:
            await executor.run(acknowledged)

        self.assertIsNotNone(failed.exception.delivery_acceptance)
        self.assertTrue(executor.delivery_accepted)
        self.assertIsNone(failed.exception.outcome)
        self.assertEqual(len(delivery.delivery_outcomes), 1)
        self.assertFalse(executor.retirement_confirmed)
        session.retirement_failure = None

        self.assertIs(type(await executor.settle()), DeliveryAcceptedCheckpoint)
        self.assertEqual(len(delivery.delivery_outcomes), 1)
        self.assertEqual([event[0] for event in session.events].count("execute"), 1)
        claim.release(owner=claim.lifecycle_owner)

    async def test_cleanup_failure_preserves_original_backpressure_until_capacity_returns(self):
        (store, acknowledged, claim) = await live_attempt()
        delivery = FullUntilReleased()

        class FailAfterFull(CheckpointSession):
            async def retire(self):
                await delivery.full_seen.wait()
                await super().retire()

        session = FailAfterFull(store)
        session.retirement_failure = OSError(errno.EIO, "PRIVATE_NATIVE")
        executor = executor_at(store, acknowledged, claim, session, delivery)

        try:
            with self.assertRaises(ExecutionFailed) as failed:
                await executor.run(acknowledged)

            self.assertGreater(len(delivery.attempted), 0)
            report = json.dumps(failure_evidence(failed.exception, secrets=()))

            self.assertIn('"errno": 5', report)
            self.assertGreater(executor._on_delivery_retry.call_count, 0)

            with self.assertRaises(OwnershipRefused):
                claim.release(owner=claim.lifecycle_owner)

            delivery.release.set()
            await asyncio.wait_for(asyncio.shield(executor._handoff_wait), 1)
            session.retirement_failure = None

            self.assertIs(type(await executor.settle()), DeliveryAcceptedCheckpoint)
            self.assertIsNone(executor._outcome)
            self.assertEqual(len(delivery.delivery_outcomes), 1)
            self.assertEqual(set(delivery.attempted), {delivery.delivery_outcomes[0].body})
            self.assertEqual([event[0] for event in session.events].count("execute"), 1)
            claim.release(owner=claim.lifecycle_owner)
        finally:
            delivery.release.set()

            if executor._handoff_wait is not None:
                await asyncio.wait_for(asyncio.shield(executor._handoff_wait), 1)

    async def test_preparation_failure_accepts_once_while_same_executor_retries_retirement(self) -> None:
        """Deliver the known refusal once while preserving unsettled resource ownership."""

        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (CheckpointSession(store), RecordingDelivery())

        session.preparation = AnalysisFailure(
            code=FailureCode.INPUT_REJECTED,
            message="Supply a geometry.",
            error=ValueError("The input contains no geometry."),
        )
        session.retirement_failure = OSError(errno.EIO, "Native cleanup failed")
        executor = executor_at(store, acknowledged, claim, session, delivery)

        with self.assertRaises(ExecutionFailed) as failed:
            await executor.run(acknowledged)

        self.assertIsNotNone(failed.exception.delivery_acceptance)
        self.assertIsNone(failed.exception.outcome)
        self.assertTrue(executor.delivery_accepted)
        self.assertFalse(executor.retirement_confirmed)
        self.assertEqual(["prepare", "retire"], [event[0] for event in session.events])
        self.assertEqual(1, len(delivery.delivery_outcomes))

        with self.assertRaises(OwnershipRefused):
            claim.release(owner=claim.lifecycle_owner)

        session.retirement_failure = None
        accepted = await executor.settle()

        self.assertIs(type(accepted), DeliveryAcceptedCheckpoint)
        self.assertIs(accepted.selection.operation, TerminalOperation.FAIL)
        self.assertTrue(executor.retirement_confirmed)
        self.assertEqual(["prepare", "retire", "retire"], [event[0] for event in session.events])
        self.assertEqual(1, len(delivery.delivery_outcomes))
        claim.release(owner=claim.lifecycle_owner)


    async def test_relay_acceptance_does_not_wait_for_native_cleanup(self):
        class PausedRetirement(CheckpointSession):
            def __init__(self, store):
                super().__init__(store)
                self.release = asyncio.Event()

            async def retire(self):
                self.retirement_started.set()
                await self.release.wait()
                await super().retire()

        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (PausedRetirement(store), FullUntilReleased())
        executor = executor_at(store, acknowledged, claim, session, delivery)
        task = asyncio.create_task(executor.run(acknowledged))

        try:
            await asyncio.wait_for(delivery.full_seen.wait(), 1)
            await asyncio.wait_for(session.retirement_started.wait(), 1)
            self.assertFalse(executor.delivery_accepted)
            delivery.release.set()
            await asyncio.wait_for(delivery.accepted.wait(), 1)
            self.assertTrue(executor.delivery_accepted)
            self.assertFalse(task.done())
            self.assertFalse(executor.retirement_confirmed)
            self.assertIsNone(executor.last_failure)

            with self.assertRaises(OwnershipRefused):
                claim.release(owner=claim.lifecycle_owner)

            self.assertIsNone(executor._outcome)
            session.release.set()
            await asyncio.wait_for(task, 1)
            claim.release(owner=claim.lifecycle_owner)
        finally:
            delivery.release.set()
            session.release.set()

            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_explicit_cancellation_stops_backpressure_without_resubmission_from_settle(self):
        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (CheckpointSession(store), FullUntilReleased())
        executor = executor_at(store, acknowledged, claim, session, delivery)
        task = asyncio.create_task(executor.run(acknowledged))

        try:
            await asyncio.wait_for(delivery.full_seen.wait(), 1)
            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task

            count = len(delivery.attempted)

            delivery.release.set()

            with self.assertRaises(ExecutionFailed):
                await executor.settle()

            self.assertEqual(len(delivery.attempted), count)
            self.assertEqual(delivery.delivery_outcomes, [])
            self.assertFalse(executor.delivery_accepted)
            self.assertIsNotNone(executor._outcome)
        finally:
            delivery.release.set()

            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_native_cleanup_cancellation_does_not_withdraw_approved_handoff(self):
        class CancelledCleanup(CheckpointSession):
            async def retire(self):
                raise asyncio.CancelledError("native cleanup interrupted")

        (store, acknowledged, claim) = await live_attempt()
        (session, delivery) = (CancelledCleanup(store), RecordingDelivery())
        executor = executor_at(store, acknowledged, claim, session, delivery)

        with self.assertRaises(asyncio.CancelledError):
            await executor.run(acknowledged)

        self.assertEqual(len(delivery.delivery_outcomes), 1)
        self.assertIsNone(executor._outcome)
        self.assertFalse(executor.retirement_confirmed)
        self.assertIsNotNone(executor.last_failure.delivery_acceptance)
        self.assertTrue(executor.last_failure.cleanup_failures)

        with self.assertRaises(OwnershipRefused):
            claim.release(owner=claim.lifecycle_owner)
