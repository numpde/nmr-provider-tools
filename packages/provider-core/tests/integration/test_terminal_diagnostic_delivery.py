"""Signed terminal delivery preserves the admitted structured occurrence.

The TLS peer proves exact retained publication and acknowledgements. Database
persistence and authorized Job-history readback are qualified by the paired API
suite; no private DiagnosticCodec payload is admitted as a public document.
"""

import asyncio
import base64
from contextlib import nullcontext
from dataclasses import replace
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock
from unittest.mock import patch
from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, sensitivity, snapshot

from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic
from provider_core.delivery_client import DeliveryClient, DeliveryEndpoint
from provider_core.delivery_logging import DeliveryNotices
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.delivery_service import DeliveryBinding, DeliveryService
from provider_core.delivery_store import QueueLimits
from provider_core.ownership import AttemptClaims
from provider_core.producer_checkpoint import DeliveryAcceptedCheckpoint
from provider_core.starting import AttemptStarter
from provider_core.transport import HttpTransport
from tests.fakes.api import api
from tests.fakes.api_tls import api_tls_peer, verify_signed_request
from tests.fakes.attempt_store import admission, record, scope
from tests.fakes.attempts import fail_response, observation, progress_response, start_response
from tests.fakes.conditions import ReportingSession
from tests.fakes.execution import LiveAttemptProbe, live_executor
from tests.fakes.job_input import response
from tests.fakes.outcomes import FailureCode


class TerminalDiagnosticDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def _deliver(self, projection_failure=None, *, with_input_source=False, summary="Cannot read the selected spectrum."):
        # These facts are explicitly authorized for both destinations in this
        # fixture. The adjacent private canary is authorized for neither.
        self.scientific_facts = {
            "cause_kind": "FixtureCoordinateIntensityMismatch",
            "coordinate_count": 128,
            "intensity_count": 127,
        }
        self.private_canary = "PRIVATE_DIAGNOSTIC_FIXTURE_NEVER_PUBLISH"
        failure_message = summary
        with sensitivity(Sensitivity.INPUT, independent=True):
            cause_kind = "FixtureCoordinateIntensityMismatch"
            coordinate_count = 128
            intensity_count = 127
            private_note = Sensitive(self.private_canary, Sensitivity.SECRET)
            error = DiagnosticError(t"{cause_kind=}; {coordinate_count=} but {intensity_count=}; {private_note=}")
        error.__cause__ = ValueError("FOREIGN_CAUSE_PRIVATE")
        input_diagnostics = ()
        reporting = ReportingSettings()
        if with_input_source:
            with sensitivity(Sensitivity.INPUT, independent=True):
                selected_points = 256
                source_error = snapshot(DiagnosticError(t"Selected spectrum has {selected_points=}."))
            input_diagnostics = (AttemptDiagnostic(acknowledge_start(record(), admission()), source_error, reporting=reporting),)
        selected_failure = AnalysisFailure(
            code=FailureCode.INPUT_REJECTED,
            message=failure_message,
            error=error,
            reporting=reporting,
            input_diagnostics=input_diagnostics,
        )
        self.diagnostic_ref = selected_failure.error.occurrence
        failure_message = AttemptDiagnostic(acknowledge_start(record(), admission()), selected_failure.error, reporting=reporting, input_diagnostics=input_diagnostics).job_text(
            acknowledge_start(record(), admission()), outcome_summary=failure_message,
        )
        self.encoded_private_evidence = base64.b64encode(selected_failure.evidence.content).decode("ascii")
        diagnostic = AttemptDiagnostic(acknowledge_start(record(), admission()), selected_failure.error, reporting=reporting, input_diagnostics=input_diagnostics)
        expected_graph = (
            diagnostic.job_diagnostic(acknowledge_start(record(), admission()))
            if projection_failure is None else diagnostic.unavailable_job_diagnostic(acknowledge_start(record(), admission()))
        )
        replies = [
            start_response(), observation(), response(), progress_response(),
            progress_response(condition_code="waiting_capacity"), progress_response(),
            observation(), progress_response(phase="running"), observation(),
            progress_response(phase="running", condition_code="waiting_capacity"),
            progress_response(phase="running"), observation(),
            fail_response(failure_code=selected_failure.code.value, failure_message=failure_message, failure_diagnostic=expected_graph),
        ]
        log_stream = io.StringIO()
        notices = DeliveryNotices(log_stream, secrets=(), reporting=ReportingSettings())
        self.addCleanup(notices.close)

        async with api_tls_peer("success", response_bodies=replies) as peer:
            selected_scope = replace(scope(), api_origin=peer.origin)
            pending = replace(record(), scope=selected_scope)
            if with_input_source:
                source = AttemptDiagnostic(acknowledge_start(pending, admission()), source_error, reporting=reporting)
                selected_failure = AnalysisFailure(
                    code=selected_failure.code, message="Cannot read the selected spectrum.",
                    error=selected_failure.error, reporting=reporting, input_diagnostics=(source,),
                )
            transport = HttpTransport(trust=peer.trust, exchange_seconds=1, retirement_seconds=0.5)
            client = api(transport, peer.origin)
            sender_transport = HttpTransport(trust=peer.trust, exchange_seconds=1, retirement_seconds=0.5)
            sender = api(sender_transport, peer.origin)
            self.addAsyncCleanup(transport.retire)
            self.addAsyncCleanup(sender_transport.retire)
            probe = LiveAttemptProbe()
            probe.scope = selected_scope
            claim = AttemptClaims.live().claim_live(pending, lifecycle_owner=probe)

            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                for child in ("delivery", "ipc"):
                    (root / child).mkdir(mode=0o700)
                published = asyncio.Event()

                def notice(failure, facts):
                    notices(failure, facts)
                    if facts["event"] == "delivery_published":
                        published.set()

                endpoint = DeliveryEndpoint(peer.origin, selected_scope.provider_ref, root / "ipc/http.sock")
                relay = DeliveryService(
                    root / "delivery",
                    limits=QueueLimits(4, 16384, 8, 32768),
                    bindings=(DeliveryBinding(endpoint, sender),),
                    request_seconds=1, retry_initial_seconds=0.01, retry_max_seconds=0.02,
                    on_notice=notice, diagnostic_status=notices.status,
                )
                relay_task = asyncio.create_task(relay.run())
                delivery = DeliveryClient(endpoint, exchange_seconds=1, retirement_seconds=0.2)
                session = ReportingSession(probe)
                session.outcome = selected_failure
                try:
                    await asyncio.wait_for(relay.ready.wait(), 1)
                    acknowledged = await AttemptStarter.live(client, claim, scope=selected_scope).start(pending)
                    with tempfile.TemporaryFile(mode="w+") as operator_stream:
                        with patch("provider_core.diagnostic_reporting.sys.stderr", operator_stream):
                            executor = live_executor(
                                client, probe, claim, session,
                                delivery=delivery, on_delivery_retry=Mock(),
                                delivery_retry_initial_seconds=0.01, delivery_retry_max_seconds=0.02,
                                allowed_job_states=frozenset({"open"}), poll_seconds=1,
                                task_settle_seconds=0.1,
                            )
                            projection = nullcontext() if projection_failure is None else patch("provider_core.diagnostic_reporting.project", side_effect=projection_failure)
                            with projection:
                                accepted = await executor.run(acknowledged)
                            self.projection_failure = executor.delivery_diagnostic_failure
                        operator_stream.seek(0)
                        self.operator_output = operator_stream.read()
                    self.assertIs(type(accepted), DeliveryAcceptedCheckpoint)
                    await asyncio.wait_for(published.wait(), 2)
                    self.assertEqual(relay.queue.inventory(peer.origin, selected_scope.provider_ref), [])
                    self.assertEqual([event[0] for event in session.events], ["prepare", "execute", "retire"])
                    self.assertIs(session.outcome, selected_failure)
                    self.assertTrue(peer.requests[-1].startswith(b"POST /provider/v1/execution-attempts/fail "))
                    verify_signed_request(peer.requests[-1], peer.request_bodies[-1], origin=peer.origin, key=sender.identity.private_key)
                    # GET observations have no request document to inspect.
                    self.api_documents = [json.loads(body) for body in peer.request_bodies if body]
                    self.assertEqual(self.api_documents[-1]["failure_code"], selected_failure.code.value)
                    self.assertEqual(self.api_documents[-1]["failure_message"], failure_message)
                    self.attempt_ref = self.api_documents[-1]["execution_attempt_ref"]
                    self.assertEqual(notices.status()["output_failures"], 0)
                    claim.release(owner=claim.lifecycle_owner)
                finally:
                    relay.request_stop()
                    await asyncio.wait_for(relay_task, 2)
                    await delivery.retire()

        self.log_documents = [json.loads(line) for line in log_stream.getvalue().splitlines()]
        self.assertTrue(self.log_documents, "The log witness must include actual delivery notices")

    async def test_long_summary_leaves_room_for_corrective_facts_in_signed_failure(self):
        await self._deliver(summary="Check the spectrum. " + "🔬" * 1000)
        message = self.api_documents[-1]["failure_message"]
        self.assertTrue(message.startswith("Check the spectrum."))
        self.assertIn("coordinate_count=128", message)
        self.assertIn("intensity_count=127", message)
        self.assertGreater(len(message), 768)
        self.assertLessEqual(len(message), 1024)

    async def test_authorized_scientific_facts_reach_api_publication(self):
        await self._deliver()
        document = self.api_documents[-1]["failure_diagnostic"]
        self.assertEqual("nmr.failure_diagnostic.v1", document["schema_id"])
        root = document["nodes"][0]
        self.assertEqual(self.diagnostic_ref, root["occurrence"])
        fields = [part["value"] for part in root["message"] if type(part) is dict and "value" in part]
        self.assertEqual(["FixtureCoordinateIntensityMismatch", 128, 127], fields)
        self.assertEqual("ValueError", document["nodes"][root["cause"]]["error_type"])
        self.assertNotIn("FOREIGN_CAUSE_PRIVATE", json.dumps(document))
        self.assertLessEqual(len(json.dumps(document, separators=(",", ":")).encode()), 4096)

    async def test_execution_forwards_separately_admitted_source_to_signed_terminal_delivery(self):
        await self._deliver(with_input_source=True)
        document = self.api_documents[-1]
        self.assertIn("selected_points=256", document["failure_message"])
        self.assertIn("Selected spectrum has", json.dumps(document["failure_diagnostic"]))
        self.assertEqual(self.diagnostic_ref, document["failure_diagnostic"]["nodes"][0]["occurrence"])
        self.assertIn("selected_points=256", self.operator_output)

    async def test_private_evidence_is_not_copied_wholesale_to_either_sink(self):
        await self._deliver()
        self.assertNotIn(self.private_canary, json.dumps(self.api_documents))
        self.assertNotIn(self.private_canary, json.dumps(self.log_documents))
        self.assertNotIn(self.encoded_private_evidence, json.dumps(self.api_documents))
        self.assertNotIn(self.encoded_private_evidence, json.dumps(self.log_documents))

    async def test_existing_api_message_and_required_operator_stream_are_helpful(self):
        await self._deliver()
        message = self.api_documents[-1]["failure_message"]
        for view in (message, self.operator_output):
            self.assertIn("coordinate_count=128", view)
            self.assertIn("intensity_count=127", view)
            self.assertIn("FixtureCoordinateIntensityMismatch", view)
            self.assertIn(self.diagnostic_ref, view)
            self.assertNotIn(self.private_canary, view)
        self.assertLessEqual(len(message), 1024)

    async def test_projection_failure_keeps_known_fail_and_frame_free_secondary_evidence(self):
        await self._deliver(RuntimeError("PRIVATE-PROJECTION-CAUSE"))
        root = self.api_documents[-1]["failure_diagnostic"]["nodes"][0]
        self.assertEqual(self.diagnostic_ref, root["occurrence"])
        self.assertTrue(root["omitted"])
        self.assertEqual("RuntimeError", self.projection_failure.error_type)
        self.assertTrue(self.projection_failure.locations)
        self.assertIn("Cannot project structured diagnostic " + self.diagnostic_ref, self.operator_output)
        self.assertIn("RuntimeError", self.operator_output)
        self.assertIn(self.projection_failure.occurrence, self.operator_output)
        self.assertNotIn("PRIVATE-PROJECTION-CAUSE", self.operator_output)
        self.assertNotIn("PRIVATE-PROJECTION-CAUSE", json.dumps(self.api_documents))
