"""Missing TLS goodbye cannot authorize partial, malformed or oversized replies."""

import asyncio
import gzip
import json
import ssl
import unittest

import anyio
import httpcore
import httpx

from provider_core.decoded_body import DecodedBodyRejected
from provider_core.api_errors import ApiFailure
from provider_core.transport import ExchangeFailed
from tests.fakes.api import api, response_headers
from tests.fakes.job_feed import page
from tests.fakes.tls_shutdown import ShutdownPeer, fixed_response


class RejectedResponseShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def assert_transient_close_failure(self, failure):
        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([fixed_response(b"data")], tunnel=tunnel, raw_close_failures=(failure,)) as peer:
                    with self.assertRaises(ExchangeFailed) as caught:
                        await peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4)

                    self.assertIn(failure, caught.exception.cleanup_failures)
                    self.assertGreaterEqual(peer.raw_close_attempts, 2)
                    self.assertGreater(peer.raw_close_successes, 0)
                    self.assertTrue(all((sock.fileno() == -1) for sock in peer.raw_sockets))

    async def test_transient_raw_eof_remains_visible_after_successful_retry(self):
        await self.assert_transient_close_failure(ssl.SSLEOFError(ssl.SSL_ERROR_EOF, "synthetic first close EOF"))

    async def test_transient_wrapped_raw_eof_remains_visible_after_retry(self):
        failure = anyio.BrokenResourceError("synthetic first close failed")
        failure.__cause__ = ssl.SSLEOFError(ssl.SSL_ERROR_EOF, "synthetic first close EOF")

        await self.assert_transient_close_failure(failure)

    async def test_cancelled_pending_raw_close_keeps_original_owner(self):
        async with ShutdownPeer([fixed_response(b"data")], tunnel=True, hold_raw_close=True) as peer:
            owner = object()
            task = asyncio.create_task(peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4, owner=owner))

            try:
                await asyncio.wait_for(peer.raw_close_started.wait(), 2)
                task.cancel("cancel pending raw close")

                with self.assertRaises(asyncio.CancelledError) as caught:
                    await asyncio.wait_for(task, 2)

                self.assertEqual(("cancel pending raw close",), caught.exception.args)
                self.assertFalse(peer.transport.retirement_confirmed)
                self.assertIs(owner, peer.transport.pending_owner)
                self.assertEqual(0, peer.raw_close_successes)
            finally:
                peer.raw_close_release.set()
                await asyncio.gather(task, return_exceptions=True)

    async def test_close_deadline_cannot_authorize_replacement(self):
        async with ShutdownPeer([fixed_response(b"data")], tunnel=False, hold_raw_close=True) as peer:
            owner = object()

            with self.assertRaises(ExchangeFailed):
                await peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4, owner=owner)

            self.assertFalse(peer.transport.retirement_confirmed)
            self.assertIs(owner, peer.transport.pending_owner)

            with self.assertRaises(ExchangeFailed):
                await peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4, owner=object())

            self.assertEqual(1, len(peer.requests))

    async def test_wrong_owner_cannot_retire_pending_raw_close(self):
        async with ShutdownPeer([fixed_response(b"data")], tunnel=True, hold_raw_close=True) as peer:
            owner = object()
            task = asyncio.create_task(peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4, owner=owner))

            try:
                await asyncio.wait_for(peer.raw_close_started.wait(), 2)

                with self.assertRaises(ExchangeFailed):
                    await peer.transport.retire(owner=object())

                self.assertIs(owner, peer.transport.pending_owner)
                self.assertFalse(peer.transport.retirement_confirmed)
                self.assertEqual(0, peer.raw_close_successes)
            finally:
                peer.raw_close_release.set()
                await asyncio.gather(task, return_exceptions=True)

    async def assert_close_failure(self, failure):
        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([fixed_response(b"data")], tunnel=tunnel, raw_close_failure=failure) as peer:
                    with self.assertRaises(ExchangeFailed) as caught:
                        await peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4)

                    self.assertIn(failure, caught.exception.cleanup_failures)
                    self.assertGreater(peer.raw_close_attempts, 0)
                    self.assertEqual(0, peer.raw_close_successes)
                    self.assertFalse(peer.transport.retirement_confirmed)

                    with self.assertRaises(ExchangeFailed):
                        await peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4)

    async def test_raw_socket_close_error_is_not_a_harmless_tls_goodbye(self):
        await self.assert_close_failure(OSError("synthetic raw close failed"))

    async def test_raw_close_eof_error_is_not_peer_goodbye(self):
        await self.assert_close_failure(ssl.SSLEOFError(ssl.SSL_ERROR_EOF, "synthetic raw close EOF"))

    async def test_wrapped_raw_close_eof_still_requires_close_proof(self):
        failure = anyio.BrokenResourceError("synthetic raw close failed")
        failure.__cause__ = ssl.SSLEOFError(ssl.SSL_ERROR_EOF, "synthetic raw close EOF")

        await self.assert_close_failure(failure)

    async def test_unrelated_ssl_error_during_raw_close_is_not_ignored(self):
        await self.assert_close_failure(ssl.SSLError(ssl.SSL_ERROR_SSL, "synthetic raw close TLS failure"))

    async def test_unrelated_broken_resource_during_raw_close_is_not_ignored(self):
        await self.assert_close_failure(anyio.BrokenResourceError("synthetic raw resource close failed"))

    # silent-defaults: allow-contract -- Ordinary negative probes allow 4 KiB of raw response and assert any original failure; specific cases tighten the bound or failure type.
    async def assert_rejected(self, wire, *, maximum_bytes=4096, decoded=False, primary=None):
        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([wire], tunnel=tunnel) as peer:
                    http_request = httpx.Request("GET", peer.origin)

                    with self.assertRaises(ExchangeFailed) as caught:
                        if decoded:
                            await peer.transport.exchange_decoded(
                                http_request,
                                maximum_bytes=maximum_bytes,
                                error_maximum_bytes=4096,
                            )
                        else:
                            await peer.transport.exchange(http_request, maximum_bytes=maximum_bytes)

                    self.assertIsNotNone(caught.exception.primary)

                    if primary is not None:
                        self.assertIsInstance(caught.exception.primary, primary)

                    self.assertTrue(peer.transport.retirement_confirmed)

                self.assertEqual(1, len(peer.requests))

    async def test_content_length_body_is_short(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: 5\r\n"
            b"\r\n"
            b"data",
        )

    async def test_content_length_body_is_entirely_absent(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: 1\r\n"
            b"\r\n",
        )

    async def test_chunk_payload_is_short(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"5\r\n"
            b"data",
        )

    async def test_chunked_body_has_no_terminal_chunk(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"4\r\n"
            b"data\r\n",
        )

    async def test_chunk_trailers_are_unterminated(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"0\r\n"
            b"X-Probe: missing-end\r\n",
        )

    async def test_chunk_size_is_malformed(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"ZZ\r\n",
            primary=httpcore.RemoteProtocolError,
        )

    async def test_chunk_payload_terminator_is_malformed(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"1\r\n"
            b"xXX",
            primary=httpcore.RemoteProtocolError,
        )

    async def test_conflicting_content_lengths(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: 1\r\n"
            b"Content-Length: 2\r\n"
            b"\r\n"
            b"x",
            primary=httpcore.RemoteProtocolError,
        )

    async def test_non_numeric_content_length(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: nope\r\n"
            b"\r\n",
            primary=httpcore.RemoteProtocolError,
        )

    async def test_malformed_header_precedes_unread_entity(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"bad header: x\r\n"
            b"Content-Length: 4\r\n"
            b"\r\n"
            b"data",
            primary=httpcore.RemoteProtocolError,
        )

    async def test_close_delimited_entity_requires_authenticated_eof(self):
        await self.assert_rejected(
            b"HTTP/1.1 200 OK\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"ambiguous",
        )

    async def test_completed_entity_exceeds_byte_limit(self):
        await self.assert_rejected(fixed_response(b"12345"), maximum_bytes=4)

    async def test_complete_http_framing_does_not_complete_truncated_gzip(self):
        encoded = gzip.compress(b"decoded")[:-4]

        await self.assert_rejected(fixed_response(encoded, headers=b"Content-Encoding: gzip\r\n"), decoded=True, primary=DecodedBodyRejected)

    async def test_reset_during_local_close_is_not_a_peer_reset(self):
        await self.assert_transient_close_failure(ConnectionResetError("local close"))

    async def test_reset_during_unwrap_requires_socket_retirement_before_discovery_retry(self):
        headers = b"".join((name + b": " + value + b"\r\n") for (name, value) in response_headers())
        response = fixed_response(json.dumps(page()).encode(), headers=headers)
        query = dict(analysis_kind_ref="nmr_predict", has_provider_execution_attempt=False, limit=1, cursor=None)

        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([response, response], tunnel=tunnel) as peer:
                    peer.unwrap_failures.append(ConnectionResetError("peer reset"))
                    client = api(peer.transport, peer.origin)

                    with self.assertRaises(ApiFailure) as caught:
                        await client.jobs(**query)

                    self.assertEqual("tls_shutdown", caught.exception.cause.network_io.stage)
                    self.assertTrue(all(sock.fileno() == -1 for sock in peer.raw_sockets))
                    self.assertTrue(peer.transport.retirement_confirmed)
                    self.assertTrue(client.can_retry_job_discovery(caught.exception))
                    self.assertFalse(client.can_refresh_hello(caught.exception))
                    self.assertEqual(1, len((await client.jobs(**query)).jobs))
                    self.assertEqual(2, len(peer.requests))

    async def test_discovery_can_retry_after_tls_shutdown_deadline_and_socket_retirement(self):
        headers = b"".join((name + b": " + value + b"\r\n") for (name, value) in response_headers())
        response = fixed_response(json.dumps(page()).encode(), headers=headers)

        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([response, response], tunnel=tunnel, hold=True) as peer:
                    client = api(peer.transport, peer.origin)

                    query = dict(analysis_kind_ref="nmr_predict", has_provider_execution_attempt=False, limit=1, cursor=None)

                    with self.assertRaises(ApiFailure) as caught:
                        await client.jobs(**query)

                    self.assertTrue(peer.shutdown_started.is_set())
                    self.assertIsInstance(caught.exception.cause.primary, TimeoutError)
                    self.assertTrue(peer.transport.retirement_confirmed)
                    self.assertEqual("tls_shutdown", caught.exception.cause.network_io.stage)
                    self.assertTrue(caught.exception.cause.network_io.deadline_cancelled)
                    self.assertTrue(client.can_retry_job_discovery(caught.exception))
                    self.assertFalse(client.can_refresh_hello(caught.exception))

                    peer.finish_shutdown.set()
                    recovered = await client.jobs(**query)

                    self.assertEqual(1, len(recovered.jobs))
                    self.assertEqual(2, len(peer.requests))
                    self.assertNotEqual(peer.requests[0], peer.requests[1])

    async def test_cancellation_during_shutdown_preserves_caller_cancellation(self):
        for tunnel in (False, True):
            with self.subTest(tunnel=tunnel):
                async with ShutdownPeer([fixed_response(b"data")], tunnel=tunnel, hold=True) as peer:
                    task = asyncio.create_task(peer.transport.exchange(httpx.Request("GET", peer.origin), maximum_bytes=4))

                    try:
                        await asyncio.wait_for(peer.shutdown_started.wait(), 2)
                        task.cancel("caller stopped shutdown probe")

                        with self.assertRaises(asyncio.CancelledError) as caught:
                            await task

                        self.assertEqual(("caller stopped shutdown probe",), caught.exception.args)
                        self.assertTrue(peer.transport.retirement_confirmed)
                    finally:
                        if not task.done():
                            task.cancel()

                        await asyncio.gather(task, return_exceptions=True)
