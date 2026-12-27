"""Lost or rejected admission must not silently become a new logical start."""

import asyncio
import json
import unittest
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_core.api import ProviderAPI
from provider_core.api_errors import ApiFailure
from provider_core.adapters.nmr.v1.signing import SigningIdentity
from provider_core.transport import ExchangeFailed
from tests.fakes.api import Transport, reply, response_headers
from tests.fakes.attempts import ATTEMPT_REF, competing_start_problem, retained_start, start_response


class AttemptStartFailureTests(unittest.IsolatedAsyncioTestCase):
    def api(self, transport):
        return ProviderAPI(
            SigningIdentity("https://api.example", "credential:test", Ed25519PrivateKey.generate()),
            transport,
            expected_topology="dev-local",
        )

    async def start(self, api, body=None, **changes):
        facts = {"job_ref": "job:example", "analysis_kind_ref": "nmr_predict", "provider_ref": "provider:example"} | changes

        return await api.start_attempt(retained_start() if body is None else body, **facts)

    async def test_invalid_retained_request_or_expected_identity_never_sends(self):
        for body in (
            retained_start(job_ref="job:other"),
            retained_start(provider_attempt_key=""),
            retained_start(provider_attempt_key="x" * 129),
            retained_start(extra=True),
            retained_start(schema_id="wrong"),
            b"{}",
            b"\xff",
            b" " * 4097,
            bytearray(retained_start()),
            retained_start().replace(b"{", b'{"job_ref":"job:example",', 1),
        ):
            transport = Transport()

            with self.subTest(body_type=type(body)), self.assertRaises(ValueError):
                await self.start(self.api(transport), body)

            self.assertEqual(transport.calls, [])

        for facts in ({"analysis_kind_ref": "bad?key"}, {"provider_ref": "bad"}, {"job_ref": "job:bad/"}):
            transport = Transport()

            with self.assertRaises(ValueError):
                await self.start(self.api(transport), **facts)

            self.assertEqual(transport.calls, [])

    async def _malformed_start_failures(self):
        for changes in (
            {"job_ref": "job:other"},
            {"analysis_kind_ref": "other"},
            {"provider_ref": "provider:other"},
            {"execution_attempt_ref": "bad"},
            {"execution_attempt_ref": []},
            {"replayed": 1},
            {"state": []},
            {"extra": "private-canary"},
            {"schema_id": "bad"},
            {"started_at": "2026-02-30T00:00:00Z"},
            {"started_at": "2026-10-18T00:00:00.000000Z"},
        ):
            response = reply(start_response(**changes))
            transport = Transport(response)
            api = self.api(transport)

            with self.subTest(changes=changes), self.assertRaises(ApiFailure) as caught:
                await self.start(api)

            yield (caught.exception, response, api, transport)

    async def test_malformed_success_keeps_admission_uncertain(self):
        async for (failure, response, api, transport) in self._malformed_start_failures():
            self.assertTrue(failure.attempt_mutation_may_have_committed)
            self.assertIs(failure.response, response)
            self.assertIs(api.last_failure, failure)
            self.assertEqual(len(transport.calls), 1)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_malformed_start_diagnostics_omit_response_content(self):
        async for (failure, _response, _api, _transport) in self._malformed_start_failures():
            self.assertNotIn("private-canary", str(failure))

    async def test_transport_cancel_and_bad_envelope_keep_uncertainty(self):
        for outcome in (
            ExchangeFailed("transport failed"),
            asyncio.CancelledError(),
            reply(b"private-canary", status=503),
            reply(start_response(), headers=()),
        ):
            transport = Transport(outcome)
            api = self.api(transport)

            with self.assertRaises(asyncio.CancelledError if isinstance(outcome, asyncio.CancelledError) else ApiFailure):
                await self.start(api)

            self.assertTrue(api.last_failure.attempt_mutation_may_have_committed)
            self.assertFalse(api.last_failure.issuance_may_have_committed)
            self.assertEqual(len(transport.calls), 1)

    async def test_competition_requires_a_correlated_start_refusal(self) -> None:
        problem = competing_start_problem()
        for refusal in (
            reply(problem, status=409, headers=response_headers(status=409, request_id=b"request:other")),
            reply(problem, status=503),
            reply(problem.replace(b"operation-conflict", b"unknown"), status=409),
            reply(problem.replace(b"job_already_attempted_by_provider", b"unknown"), status=409),
        ):
            with self.assertRaises(ApiFailure) as caught:
                await self.start(self.api(Transport(refusal)))
            self.assertTrue(caught.exception.attempt_mutation_may_have_committed)

        client = self.api(Transport(reply(problem, status=409)))
        with self.assertRaises(ApiFailure) as caught:
            await client.progress_attempt(ATTEMPT_REF, phase="running", condition_code=None)
        self.assertTrue(caught.exception.attempt_mutation_may_have_committed)

    async def _start_refusals_after_lost_response(self):
        for (status, kind, code, uncertain) in (
            (401, "authentication-failed", "signature_expired", False),
            (408, "request-body-timeout", "request_body_timeout", False),
            (409, "operation-conflict", "provider_attempt_key_conflict", False),
            (409, "operation-conflict", "job_provider_attempt_limit_reached", False),
            (409, "operation-conflict", "job_attempt_limit_reached", False),
            (409, "operation-conflict", "project_purge_in_progress", True),
            (403, "authorization-denied", "authorization_denied", True),
            (404, "not-found", "resource_not_found", True),
            (503, "service-unavailable", "service_unavailable", True),
        ):
            problem = {
                "type": "urn:nmr-api:problem:" + kind,
                "title": "private-canary",
                "status": status,
                "instance": "urn:nmr-api:request:test",
                "request_id": "request:test",
                "code": code,
                "detail": "private-canary",
            }

            transport = Transport(
                ExchangeFailed("response lost"),
                reply(json.dumps(problem).encode(), status=status, headers=response_headers(status=status, request_id=b"request:test")),
            )

            api = self.api(transport)

            with self.assertRaises(ApiFailure) as earlier:
                await self.start(api)

            with self.assertRaises(ApiFailure) as current:
                await self.start(api)

            yield (earlier.exception, current.exception, uncertain)

    async def test_current_send_refusal_does_not_erase_prior_uncertainty(self):
        async for (earlier_failure, current_failure, uncertain) in self._start_refusals_after_lost_response():
            self.assertTrue(earlier_failure.attempt_mutation_may_have_committed)
            self.assertEqual(current_failure.attempt_mutation_may_have_committed, uncertain)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_start_refusal_diagnostics_omit_problem_content(self):
        async for (_earlier_failure, current_failure, _uncertain) in self._start_refusals_after_lost_response():
            self.assertNotIn("private-canary", str(current_failure))
