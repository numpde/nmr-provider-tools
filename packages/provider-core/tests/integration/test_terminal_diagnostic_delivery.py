"""Pending API/log acceptance: useful scientific evidence must survive publication.

The expected failures expose the current evidence-routing gap, not permission to
copy ProtectedEvidence wholesale. Setup proves real signed terminal publication;
it runs outside expected-failure handling so unrelated setup failures stay red.
No future API envelope or diagnostic endpoint is assumed. Readback needs the
versioned server contract and is not established by this TLS peer.
"""

import asyncio
import base64
from dataclasses import replace
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock

from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import ProtectedEvidence
from provider_core.delivery_client import DeliveryClient, DeliveryEndpoint
from provider_core.delivery_logging import DeliveryNotices
from provider_core.delivery_service import DeliveryBinding, DeliveryService
from provider_core.delivery_store import QueueLimits
from provider_core.ownership import AttemptClaims
from provider_core.producer_checkpoint import DeliveryAcceptedCheckpoint
from provider_core.starting import AttemptStarter
from provider_core.transport import HttpTransport
from tests.fakes.api import api
from tests.fakes.api_tls import api_tls_peer, verify_signed_request
from tests.fakes.attempt_store import record, scope
from tests.fakes.attempts import fail_response, observation, progress_response, start_response
from tests.fakes.conditions import ReportingSession
from tests.fakes.execution import LiveAttemptProbe, live_executor
from tests.fakes.job_input import response
from tests.fakes.outcomes import FailureCode


def _contains_facts(document, expected):
    """Require actual structured facts, not JSON hidden inside a message string."""
    if type(document) is dict:
        return all(document.get(name) == value for name, value in expected.items()) or any(
            _contains_facts(child, expected) for child in document.values()
        )
    if type(document) is list:
        return any(_contains_facts(child, expected) for child in document)
    return False


def _contains_reference(document, expected_reference):
    """Find the exact Attempt reference without choosing a future wire envelope."""
    if type(document) is str:
        return document == expected_reference
    if type(document) is dict:
        return any(_contains_reference(child, expected_reference) for child in document.values())
    if type(document) is list:
        return any(_contains_reference(child, expected_reference) for child in document)
    return False


class TerminalDiagnosticDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # These facts are explicitly authorized for both destinations in this
        # fixture. The adjacent private canary is authorized for neither.
        self.scientific_facts = {
            "cause_kind": "FixtureCoordinateIntensityMismatch",
            "coordinate_count": 128,
            "intensity_count": 127,
        }
        self.private_canary = "PRIVATE_DIAGNOSTIC_FIXTURE_NEVER_PUBLISH"
        failure_message = "Cannot read the selected spectrum."
        selected_failure = AnalysisFailure(
            code=FailureCode.INPUT_REJECTED,
            message=failure_message,
            evidence=ProtectedEvidence(
                "fixture.diagnostic.v1",
                json.dumps({
                    "scientific_cause": self.scientific_facts,
                    "private_note": self.private_canary,
                }).encode(),
            ),
        )
        self.encoded_private_evidence = base64.b64encode(selected_failure.evidence.content).decode("ascii")
        replies = [
            start_response(), observation(), response(), progress_response(),
            progress_response(condition_code="waiting_capacity"), progress_response(),
            observation(), progress_response(phase="running"), observation(),
            progress_response(phase="running", condition_code="waiting_capacity"),
            progress_response(phase="running"), observation(),
            fail_response(failure_code=selected_failure.code.value, failure_message=failure_message),
        ]
        log_stream = io.StringIO()
        notices = DeliveryNotices(log_stream, secrets=())
        self.addCleanup(notices.close)

        async with api_tls_peer("success", response_bodies=replies) as peer:
            selected_scope = replace(scope(), api_origin=peer.origin)
            pending = replace(record(), scope=selected_scope)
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
                    accepted = await live_executor(
                        client, probe, claim, session,
                        delivery=delivery, on_delivery_retry=Mock(),
                        delivery_retry_initial_seconds=0.01, delivery_retry_max_seconds=0.02,
                        allowed_job_states=frozenset({"open"}), poll_seconds=1,
                        task_settle_seconds=0.1,
                    ).run(acknowledged)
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

    @unittest.expectedFailure
    def test_authorized_scientific_facts_reach_api_publication(self):
        # Known gap: terminal selection currently discards outcome evidence.
        self.assertTrue(
            any(
                _contains_facts(document, self.scientific_facts)
                and _contains_reference(document, self.attempt_ref)
                for document in self.api_documents
            ),
            "API publication lost the authorized scientific cause and both array lengths",
        )

    @unittest.expectedFailure
    def test_authorized_scientific_facts_reach_delivery_notice_log(self):
        # Known gap: transport notices do not carry the selected science evidence.
        self.assertTrue(
            any(
                _contains_facts(document, self.scientific_facts)
                and _contains_reference(document, self.attempt_ref)
                for document in self.log_documents
            ),
            "Operator logs lost the authorized scientific cause and both array lengths",
        )

    def test_private_evidence_is_not_copied_wholesale_to_either_sink(self):
        self.assertNotIn(self.private_canary, json.dumps(self.api_documents))
        self.assertNotIn(self.private_canary, json.dumps(self.log_documents))
        self.assertNotIn(self.encoded_private_evidence, json.dumps(self.api_documents))
        self.assertNotIn(self.encoded_private_evidence, json.dumps(self.log_documents))
