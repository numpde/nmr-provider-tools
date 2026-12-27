"""A stale discovery page loses one START over TLS and still delivers its next Job."""

import asyncio
import json
import unittest
from dataclasses import replace

from provider_core.api import ProviderAPI
from provider_core.job_service import JobOffering
from provider_core.ownership import LiveAttemptLimits
from provider_core.transport import HttpTransport
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from tests.fakes.api import api, response_headers
from tests.fakes.api_tls import api_tls_peer
from tests.fakes.attempts import ATTEMPT_REF, competing_start_problem, observation, progress_response, start_response
from tests.fakes.checkpoint_execution import RecordingDelivery
from tests.fakes.hello import receipt
from tests.fakes.job_feed import page
from tests.fakes.job_input import response
from tests.fakes.job_service import ResidentWorker, job_service
from tests.fakes.live_analysis import LiveSession


class CompetingStartTests(unittest.IsolatedAsyncioTestCase):
    async def test_loser_retires_before_one_slot_can_deliver_the_next_job(self) -> None:
        feed = page()
        feed["next_cursor"] = None
        feed["jobs"].insert(0, {**feed["jobs"][0], "job_ref": "job:competing"})
        start_requests = []
        stopping = asyncio.Event()
        loser, winner = LiveSession(), LiveSession()
        loser.release.clear()
        sessions = iter((loser, winner))

        async def respond(head: bytes, body: bytes) -> bytes:
            path = head.split(b" ", 2)[1].partition(b"?")[0]
            peer.response_status = 200
            peer.response_headers = response_headers()
            if path.endswith(b"/hello"):
                return receipt()
            if path.endswith(b"/jobs"):
                document = json.dumps(feed).encode()
                feed["jobs"].clear()
                return document
            if path.endswith(b"/start"):
                request = json.loads(body)
                start_requests.append(request)
                if request["job_ref"] == "job:competing":
                    peer.response_status = 409
                    peer.response_headers = response_headers(status=409, request_id=b"request:test")
                    return competing_start_problem()
                return start_response()
            if path.endswith(b"/input"):
                return response()
            if path.endswith(b"/progress"):
                return progress_response(phase=json.loads(body)["phase"])
            if path.endswith(ATTEMPT_REF.encode()):
                return observation()
            self.fail(f"Unexpected provider request to {path!r}")

        async with api_tls_peer("success", response_factory=respond) as peer:
            def client() -> ProviderAPI:
                return api(HttpTransport(trust=peer.trust, exchange_seconds=2, retirement_seconds=1), peer.origin)

            delivery = RecordingDelivery()
            delivery.endpoint = replace(delivery.endpoint, api_origin=peer.origin)
            offering = JobOffering(
                AnalysisOffering("nmr_predict", "Test science"), ResidentWorker(), "test-provider", "one", lambda: next(sessions)
            )
            service = job_service(
                offerings=(offering,),
                limits=LiveAttemptLimits(1, 262144, 131072),
                new_api=client,
                new_delivery=lambda: delivery,
                stopping=stopping,
                execution_stopping=stopping,
            )
            with self.assertLogs("provider_core.job_service", level="INFO") as logged:
                task = asyncio.create_task(service.serve())
                try:
                    await asyncio.wait_for(loser.retiring.wait(), 3)
                    self.assertTrue(service.claims.owns_job(service.scopes["nmr_predict"], "job:competing"))
                    self.assertEqual(1, len(start_requests))
                    loser.release.set()
                    await asyncio.wait_for(delivery.accepted.wait(), 5)
                finally:
                    loser.release.set()
                    stopping.set()
                    await asyncio.wait_for(task, 4)

        self.assertNotIn("PRIVATE_SERVER_DETAIL", "".join(logged.output))
        self.assertEqual(["job:competing", "job:example"], [request["job_ref"] for request in start_requests])
        self.assertFalse(any(request.get("allow_additional_attempt") for request in start_requests))
        self.assertEqual(["retire"], loser.events)
        self.assertEqual(["prepare", "execute", "retire"], winner.events)
        self.assertEqual(["job:example"], [item.job_ref for item in delivery.delivery_outcomes])
        self.assertEqual((), service.claims.live_owners())
