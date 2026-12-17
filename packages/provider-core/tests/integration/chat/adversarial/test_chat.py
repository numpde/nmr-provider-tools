"""Chat failures preserve private causes without retries or leaked model text."""

import asyncio
import gzip
import json
import os
import ssl
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

from provider_core.analysis import AnalysisFailure
from provider_core.chat import ChatEndpoint, ChatEndpointSpec, ChatFailed
from provider_core.conversation import ToolFinished
from provider_core.diagnostics import operator_redactor
from provider_core.interpreter import InterpretationFailed
from provider_core.interpreter_settings import InterpreterSettings
from provider_core.transport import ExchangeFailed, HttpResponse, HttpTransport
from tests.fakes.conversation import call, interpreter_test_limits
from tests.fakes.outcomes import FailureCode
from tests.fakes.tls_peer import TlsPeer


PREPARE_TOOLS = [{"type": "function", "function": {"name": "prepare", "parameters": {"type": "object"}}}]


class ChatCarrierRejectionTests(unittest.IsolatedAsyncioTestCase):
    def scripted_settings(self, exchange: AsyncMock) -> InterpreterSettings:
        """Use the actual request and reply owners with one synthetic endpoint."""
        transport = SimpleNamespace(exchange_decoded=exchange, retire=AsyncMock(), retirement_confirmed=True)
        spec = self.spec("https://example.invalid/chat")

        def endpoint(**_limits) -> ChatEndpoint:
            return ChatEndpoint(spec, transport=transport, request_bytes=32768, response_bytes=8192)

        policy = interpreter_test_limits() | {
            "interpretation_budget_seconds": 10,
            "reject_combined_messages_and_tools_over_bytes": 16384,
            "total_http_attempts_per_turn": 1,
        }

        return InterpreterSettings((endpoint,), policy=policy, secrets=(spec.api_key,))

    async def test_capture_and_replay_reject_list_content_before_any_tool_or_second_case(self) -> None:
        """Replay original decoded bytes through the parser, including whitespace."""
        message = call("chosen", "prepare", {}) | {"content": ["synthetic"]}
        raw = json.dumps({"choices": [{"message": message, "finish_reason": "tool_calls"}]}, indent=2).encode()
        headers = ((b"content-type", b"application/json"),)
        send = AsyncMock(return_value=HttpResponse(200, headers, raw))
        dispatch = AsyncMock(return_value=ToolFinished("prepared"))
        causes = []

        # This single-turn proof freezes only the budget clock so the entire
        # request can be compared byte for byte, including the SDK state.
        with tempfile.TemporaryFile() as evidence, patch("provider_core.interpreter._now", return_value=100.0):
            async def capture(request, **limits) -> HttpResponse:
                response = await send(request, **limits)
                record = {
                    "identity": json.loads(limits["owner"].identity),
                    "request": request.content.decode(),
                    "status": response.status,
                    "reply": response.body.decode(),
                }
                encoded = json.dumps(record)
                self.assertTrue(encoded == redact(encoded), "Credential in synthetic capture")
                self.assertFalse("example.invalid" in encoded, "Endpoint URL in synthetic capture")
                evidence.write(encoded.encode())
                evidence.flush()

                return response

            async def replay(request, **limits) -> HttpResponse:
                evidence.seek(0)
                record = json.load(evidence)
                self.assertEqual(record["identity"], json.loads(limits["owner"].identity))
                self.assertTrue(record["request"].encode() == request.content, "Replay request changed")
                body = record["reply"].encode()
                self.assertTrue(raw == body, "Decoded response bytes changed")
                self.assertLessEqual(len(body), limits["maximum_bytes"])

                return HttpResponse(record["status"], headers, body)

            for handler in (capture, replay):
                exchange = AsyncMock(side_effect=handler)
                settings = self.scripted_settings(exchange)
                redact = operator_redactor(secrets=settings.diagnostic_secrets)
                with self.assertRaises(InterpretationFailed) as rejected:
                    for case in ("first", "queued"):
                        interpreter = settings.new_interpreter()
                        await interpreter.run([{"role": "user", "content": case}], PREPARE_TOOLS, dispatch)

                cause = rejected.exception.final_failure.cause.cause
                self.assertIn("content", str(cause))
                causes.append((type(cause), str(cause)))
                self.assertTrue(interpreter.retirement_confirmed)
                exchange.assert_awaited_once()
                send.assert_awaited_once()
                dispatch.assert_not_awaited()

        self.assertEqual(causes[0], causes[1])

    async def test_unsupported_assistant_fields_report_the_reply_before_any_tool_effect(self) -> None:
        """An unusable service reply cannot justify blaming input or disclosing a credential."""
        for field in ("content", "reasoning_content", "tool_calls", "echo", None):
            with self.subTest(field=field):
                message = call("chosen", "prepare", {}) | {"content": None}
                if field == "echo":
                    message["content"] = "PRIVATE_KEY"
                elif field is not None:
                    message[field] = ["PRIVATE_MODEL_TEXT"]

                body = json.dumps({"choices": [{"message": message, "finish_reason": "tool_calls"}]}).encode()
                response = HttpResponse(200, ((b"content-type", b"application/json"),), body)
                exchange = AsyncMock(return_value=response)
                interpreter = self.scripted_settings(exchange).new_interpreter()
                dispatch = AsyncMock(return_value=ToolFinished("prepared"))

                if field is None:
                    selected = await interpreter.run([], PREPARE_TOOLS, dispatch)
                    self.assertEqual("prepared", selected.value)
                    dispatch.assert_awaited_once_with("prepare", {}, not_after=ANY)
                else:
                    with self.assertRaises(InterpretationFailed) as caught:
                        await interpreter.run([], PREPARE_TOOLS, dispatch)

                    dispatch.assert_not_awaited()
                    outcome = AnalysisFailure(
                        code=FailureCode.INTERPRETER_FAILED,
                        message="Check your input.",
                        error=caught.exception,
                        reporting=interpreter.reporting,
                    )
                    self.assertIn("unsupported reply", outcome.message)
                    self.assertNotIn("Check your input", outcome.message)
                    self.assertNotIn("PRIVATE", outcome.message)
                    if field in ("content", "reasoning_content"):
                        self.assertIn(field, str(caught.exception.final_failure.cause.cause))
                    if field == "echo":
                        self.assertIn("credential", str(caught.exception.final_failure.cause.cause))

                exchange.assert_awaited_once()
                self.assertTrue(interpreter.retirement_confirmed)

    async def _oversized_error_failure(self):
        async with TlsPeer(
            "success",
            response_status=429,
            response_body=gzip.compress(b"PRIVATE" * 1000),
            response_headers=((b"Content-Encoding", b"gzip"), (b"X-Request-ID", b"fixture-request"))
        ) as peer:
            transport = HttpTransport(trust=peer.trust, exchange_seconds=1, retirement_seconds=0.5)

            endpoint = ChatEndpoint(
                self.spec(peer.origin + "/chat"),
                transport=transport,
                request_bytes=4096,
                response_bytes=8192,
                error_response_bytes=64
            )

            self.addAsyncCleanup(endpoint.retire)

            with self.assertRaises(ChatFailed) as caught:
                await endpoint.complete([], [])

            yield (caught.exception, endpoint, peer)

    async def test_error_body_limit_keeps_received_status_and_original_failure(self):
        async for (failure, endpoint, peer) in self._oversized_error_failure():
            self.assertEqual(failure.cause.response_head.status, 429)
            self.assertEqual(failure.cause.primary.reason, "size_limit")

            self.assertIn(
                (b"x-request-id", b"fixture-request"),
                [(header_name.lower(), header_value) for (header_name, header_value) in failure.cause.response_head.headers]
            )

            self.assertTrue(endpoint.retirement_confirmed)
            self.assertEqual(len(peer.requests), 1)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_oversized_error_diagnostics_omit_body(self):
        async for (failure, _endpoint, _peer) in self._oversized_error_failure():
            self.assertNotIn("PRIVATE", str(failure))

    async def test_absolute_turn_deadline_bounds_a_longer_exchange_budget(self):
        async with TlsPeer("headers-stall") as peer:
            transport = HttpTransport(trust=peer.trust, exchange_seconds=3, retirement_seconds=0.5)

            endpoint = ChatEndpoint(
                self.spec(peer.origin + "/chat"),
                transport=transport,
                request_bytes=4096,
                response_bytes=4096
            )

            with self.assertRaises(ChatFailed):
                await asyncio.wait_for(endpoint.complete([], [], not_after=asyncio.get_running_loop().time() + 0.25), 1.5)

            self.assertEqual(len(peer.requests), 1)
            await endpoint.retire()
            self.assertTrue(endpoint.retirement_confirmed)
            await asyncio.wait_for(peer.closed.wait(), 1)

    async def _http_rejection(self):
        prompt = (
            'PRIVATE_INPUT quoted "source"\n'
            'C 0 0 0; api_key=PRIVATE_KEY'
        )

        body = (
            json
            .dumps(
                {
                    "error": {
                        "message": "Unsupported tool_choice. Echo: " + prompt + "; escaped: " + json.dumps(prompt)[1:-1],
                        "type": "invalid_request_error",
                        "code": "unsupported_parameter",
                        "param": "tool_choice",
                        "request": "PRIVATE_UNRELATED_BODY",
                    }
                },
            )
            .encode()
        )

        response = HttpResponse(400, ((b"content-type", b"application/json"),), body)
        transport = SimpleNamespace(exchange_decoded=AsyncMock(return_value=response), retire=AsyncMock(), retirement_confirmed=True)

        endpoint = ChatEndpoint(
            self.spec("https://example.invalid/chat"),
            transport=transport,
            request_bytes=4096,
            response_bytes=16384
        )

        with self.assertRaises(ChatFailed) as caught:
            await endpoint.complete([{"role": "user", "content": prompt}], [])

        return (caught.exception, response, transport)

    async def test_http_rejection_keeps_error_fields(self):
        (failure, response, transport) = await self._http_rejection()
        evidence = failure.endpoint_error

        self.assertIn("Unsupported tool_choice", evidence["message"])
        self.assertEqual(evidence["code"], "unsupported_parameter")
        self.assertEqual(evidence["param"], "tool_choice")
        self.assertIs(failure.response, response)
        transport.exchange_decoded.assert_awaited_once()

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_http_rejection_diagnostics_omit_prompt_and_key(self):
        (failure, _response, _transport) = await self._http_rejection()

        self.assertNotIn("PRIVATE", json.dumps(failure.endpoint_error))
        self.assertNotIn("C 0 0 0", json.dumps(failure.endpoint_error))

    async def _unreadable_error_failures(self):
        for body in (
            b"<html>PRIVATE</html>",
            b'{"error":{"message":"PRIVATE',
            json.dumps({"error": {"message": "PRIVATE" * 2000}}).encode()
        ):
            with self.subTest(length=len(body)):
                response = HttpResponse(400, (), body)
                transport = SimpleNamespace(exchange_decoded=AsyncMock(return_value=response), retire=AsyncMock(), retirement_confirmed=True)

                endpoint = ChatEndpoint(
                    self.spec("https://example.invalid/chat"),
                    transport=transport,
                    request_bytes=4096,
                    response_bytes=32768
                )

                with self.assertRaises(ChatFailed) as caught:
                    await endpoint.complete([], [])

                yield caught.exception

    async def test_unreadable_error_detail_preserves_status(self):
        async for failure in self._unreadable_error_failures():
            self.assertEqual(failure.response.status, 400)
            self.assertIn("detail_unavailable", failure.endpoint_error)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_unreadable_error_diagnostics_omit_partial_body(self):
        async for failure in self._unreadable_error_failures():
            self.assertNotIn("PRIVATE", json.dumps(failure.endpoint_error))

    async def test_interruption_keeps_exact_transport_primary_and_its_previous_explicit_cause(self):
        previous = OSError("PRIVATE earlier interruption cause")
        interruption = asyncio.CancelledError()
        interruption.__cause__ = previous
        failure = ExchangeFailed("Authored interrupted exchange", primary=interruption)
        transport = SimpleNamespace(exchange_decoded=AsyncMock(side_effect=interruption), last_failure=failure)

        endpoint = ChatEndpoint(
            self.spec("https://example.invalid/chat"),
            transport=transport,
            request_bytes=4096,
            response_bytes=4096
        )

        with self.assertRaises(asyncio.CancelledError) as caught:
            await endpoint.complete([], [])

        self.assertIs(caught.exception, interruption)
        self.assertIs(type(interruption.__cause__), ChatFailed)
        self.assertIs(interruption.__cause__.cause, failure)
        self.assertIs(failure.primary, interruption)
        self.assertIs(interruption.__cause__.interruption_cause, previous)
        transport.exchange_decoded.assert_awaited_once()

    async def test_peer_retires_an_observed_tls_handshake_that_never_reaches_its_http_handler(self):
        writer = None

        try:
            async with TlsPeer("success", handshake_seconds=0.25) as peer:
                (incoming, outgoing) = (ssl.MemoryBIO(), ssl.MemoryBIO())
                client = peer.trust.wrap_bio(incoming, outgoing, server_side=False, server_hostname="localhost")

                with self.assertRaises(ssl.SSLWantReadError):
                    client.do_handshake()

                port = peer.server.sockets[0].getsockname()[1]
                (reader, writer) = await asyncio.open_connection("127.0.0.1", port)

                writer.write(outgoing.read())
                await writer.drain()
                await asyncio.wait_for(peer.handshake_received.wait(), 1)
                self.assertEqual(peer.server_names, ["localhost"])
                self.assertEqual(1, len(peer.handlers))

            # Retirement joins the handshake owner even without an HTTP request
            self.assertTrue(all(task.done() for task in peer.handlers))
            await asyncio.wait_for(reader.read(), 1)
            self.assertTrue(reader.at_eof())
            self.assertEqual(peer.requests, [])
        finally:
            if writer is not None:
                writer.close()
                await writer.wait_closed()

    def spec(self, url):
        return ChatEndpointSpec(
            configuration_id="local-test",
            model="fixture-model",
            url=url,
            api_key="PRIVATE_KEY",
            reasoning_effort=None
        )

    async def test_oversized_request_is_rejected_before_http(self):
        transport = SimpleNamespace(exchange_decoded=AsyncMock(), retire=AsyncMock(), retirement_confirmed=True)

        endpoint = ChatEndpoint(
            self.spec("https://example.invalid/chat"),
            transport=transport,
            request_bytes=64,
            response_bytes=4096
        )

        with self.assertRaises(ChatFailed) as caught:
            await endpoint.complete([{"role": "user", "content": "PRIVATE_SOURCE" * 100}], [])

        self.assertEqual("request_limit", caught.exception.reason)
        transport.exchange_decoded.assert_not_awaited()

    async def _malformed_reply_failures(self):
        for (status, body) in (
            (401, b"PRIVATE_KEY PRIVATE_SOURCE"),
            (200, b'{"choices":[],"choices":[]}'),
            (200, b'{"choices": []}'),
            (200, b"PRIVATE_SOURCE invalid json"),
            (200, json.dumps({"choices": [{"message": {"role": "assistant"}, "finish_reason": "length"}]}).encode()),
            (200, json.dumps({"choices": [{"message": {"role": "assistant"}, "finish_reason": None}]}).encode()),
            (200, json.dumps({"choices": [{"message": {"role": "assistant"}, "finish_reason": "content_filter"}]}).encode()),
            (200, json.dumps({"choices": [{"message": {"role": "x" * 1024}, "finish_reason": "stop"}]}).encode()),
            (200, json.dumps({"choices": [{"message": {"role": "assistant"}, "finish_reason": "x" * 1024}]}).encode()),
        ):
            with self.subTest(status=status, body=body):
                response = HttpResponse(status, ((b"content-type", b"application/json"),), body)

                transport = SimpleNamespace(
                    exchange_decoded=AsyncMock(return_value=response),
                    retire=AsyncMock(),
                    retirement_confirmed=True
                )

                endpoint = ChatEndpoint(
                    self.spec("https://example.invalid/chat"),
                    transport=transport,
                    request_bytes=4096,
                    response_bytes=4096
                )

                with self.assertRaises(ChatFailed) as caught:
                    await endpoint.complete([], [])

                yield (caught.exception, response, transport)

    async def test_http_failure_and_malformed_replies_keep_raw_evidence(self):
        async for (failure, response, transport) in self._malformed_reply_failures():
            transport.exchange_decoded.assert_awaited_once()
            self.assertIs(failure.response, response)

            if failure.cause is not None:
                self.assertLess(len(str(failure.cause)), 512)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_malformed_reply_diagnostics_omit_body(self):
        async for (failure, _response, _transport) in self._malformed_reply_failures():
            self.assertNotIn("PRIVATE", str(failure))

    async def test_consumed_response_limit_and_trickle_deadline_retire_actual_connections(self):
        for (mode, maximum) in (("success", 16), ("trickle", 4096)):
            with self.subTest(mode=mode):
                async with TlsPeer(mode, response_body=b"x" * 100) as peer:
                    transport = HttpTransport(trust=peer.trust, exchange_seconds=0.15, retirement_seconds=0.5)

                    endpoint = ChatEndpoint(
                        self.spec(peer.origin + "/chat"),
                        transport=transport,
                        request_bytes=4096,
                        response_bytes=maximum
                    )

                    self.addAsyncCleanup(endpoint.retire)

                    with self.assertRaises(ChatFailed) as caught:
                        await asyncio.wait_for(endpoint.complete([], []), 2)

                    self.assertIsInstance(caught.exception.cause, ExchangeFailed)
                    self.assertTrue(endpoint.retirement_confirmed)
                    self.assertEqual(len(peer.requests), 1)
                    await asyncio.wait_for(peer.closed.wait(), 1)

    async def test_cancelled_exchange_is_retired_and_remains_cancellation(self):
        async with TlsPeer("headers-stall") as peer:
            transport = HttpTransport(trust=peer.trust, exchange_seconds=1, retirement_seconds=0.5)

            endpoint = ChatEndpoint(
                self.spec(peer.origin + "/chat"),
                transport=transport,
                request_bytes=4096,
                response_bytes=4096
            )

            self.addAsyncCleanup(endpoint.retire)
            task = asyncio.create_task(endpoint.complete([], []))

            await asyncio.wait_for(peer.received.wait(), 1)
            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task

            self.assertTrue(endpoint.retirement_confirmed)
            await asyncio.wait_for(peer.closed.wait(), 1)

    async def test_unconfirmed_retirement_preserves_the_transport_failure(self):
        failure = ExchangeFailed("Resource retirement is unconfirmed", primary=OSError("PRIVATE"))

        transport = SimpleNamespace(
            exchange_decoded=AsyncMock(side_effect=failure),
            retire=AsyncMock(side_effect=failure),
            retirement_confirmed=False
        )

        endpoint = ChatEndpoint(
            self.spec("https://example.invalid/chat"),
            transport=transport,
            request_bytes=4096,
            response_bytes=4096
        )

        with self.assertRaises(ChatFailed) as caught:
            await endpoint.complete([], [])

        self.assertIs(caught.exception.cause, failure)
        self.assertFalse(endpoint.retirement_confirmed)

        with self.assertRaises(ChatFailed) as retired:
            await endpoint.retire()

        self.assertIs(retired.exception.cause, failure)

    async def test_lost_reply_does_not_repeat_the_potentially_billed_post(self):
        async def lose_reply(_request_head, _body):
            return None

        async with TlsPeer("success", response_factory=lose_reply) as peer:
            transport = HttpTransport(trust=peer.trust, exchange_seconds=1, retirement_seconds=0.5)

            endpoint = ChatEndpoint(
                self.spec(peer.origin + "/chat"),
                transport=transport,
                request_bytes=4096,
                response_bytes=4096
            )

            self.addAsyncCleanup(endpoint.retire)

            with self.assertRaises(ChatFailed):
                await endpoint.complete([], [])

            self.assertEqual(len(peer.requests), 1)
            self.assertTrue(endpoint.retirement_confirmed)

    def test_non_https_credentials_queries_and_fragments_are_not_endpoint_authority(self):
        for url in (
            "http://example.invalid/chat",
            "https://user:secret@example.invalid/chat",
            "https://example.invalid/chat?secret=x",
            "https://example.invalid/chat#fragment",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.spec(url)
