"""Remote writes keep HTTP backpressure and retirement without a local file fd."""

import asyncio
import hashlib
import ssl
import unittest
from unittest.mock import patch

import httpx

from provider_core.transport import ExchangeFailed, HttpTransport
from tests.fakes.transport import Client, Stream


class RetainedWriter:
    def __init__(self, *, release, failure=None):
        self.release = release
        self.failure = failure
        self.entered = asyncio.Event()
        self.chunks = []
        self.task = None
        self.validated = False

    @property
    def pending(self):
        return self.task is not None

    async def validate(self):
        self.validated = True

    async def write(self, chunk):
        async def original_write():
            self.entered.set()
            await self.release.wait()

            if not (self.failure is None):
                raise self.failure

            self.chunks.append(chunk)

        self.task = asyncio.create_task(original_write())
        await self.settle()

    async def settle(self):
        original = self.task
        await asyncio.wait({original})
        self.task = None
        original.result()


class StreamedWriterTests(unittest.IsolatedAsyncioTestCase):
    def transport(self):
        return HttpTransport(trust=ssl.create_default_context(), exchange_seconds=2, retirement_seconds=0.03)

    async def test_streaming_bounds_each_write_and_keeps_original_response_facts(self):
        release = asyncio.Event()

        release.set()
        writer = RetainedWriter(release=release)
        chunks = [b"a" * 100003, b"", b"bc", b"d" * 80001]
        client = Client(Stream(chunks))
        charged = []
        transport = self.transport()

        with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
            response = await transport.exchange_to(
                httpx.Request("GET", "https://store.example/input"),
                writer=writer,
                maximum_bytes=sum(map(len, chunks)),
                account_bytes=charged.append,
            )

        self.assertTrue(writer.validated)
        self.assertTrue(all(((type(chunk) is bytes) and (0 < len(chunk) <= 65536)) for chunk in writer.chunks))
        self.assertEqual(b"".join(chunks), b"".join(writer.chunks))
        self.assertEqual(sum(map(len, chunks)), response.byte_length)
        self.assertEqual("sha256:" + hashlib.sha256(b"".join(chunks)).hexdigest(), response.content_hash)
        self.assertEqual(list(map(len, chunks)), charged)
        self.assertTrue(transport.retirement_confirmed)
        self.assertTrue(client.closed and client.stream.closed)

    async def test_byte_limit_accounts_but_never_writes_the_refused_chunk(self):
        release = asyncio.Event()

        release.set()
        writer = RetainedWriter(release=release)
        client = Client(Stream([b"abc", b"de"]))
        charged = []
        transport = self.transport()

        with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
            with self.assertRaises(ExchangeFailed):
                await transport.exchange_to(
                    httpx.Request("GET", "https://store.example/input"),
                    writer=writer,
                    maximum_bytes=4,
                    account_bytes=charged.append,
                )

        self.assertEqual([3, 2], charged)
        self.assertEqual([b"abc"], writer.chunks)
        self.assertTrue(transport.retirement_confirmed)

    async def test_cancelled_exchange_keeps_original_write_and_late_failure(self):
        release = asyncio.Event()
        failure = OSError("remote disk full")
        writer = RetainedWriter(release=release, failure=failure)
        received = []

        class ObservedStream(Stream):
            async def __aiter__(self):
                for chunk in self.chunks:
                    received.append(chunk)

                    yield chunk

        client = Client(ObservedStream([b"first", b"must not be fetched"]))
        transport = self.transport()
        owner = object()

        with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
            task = asyncio.create_task(
                transport.exchange_to(
                    httpx.Request("GET", "https://store.example/input"),
                    writer=writer,
                    maximum_bytes=100,
                    owner=owner,
                )
            )

            try:
                await asyncio.wait_for(writer.entered.wait(), 1)
                task.cancel()

                with self.assertRaises(asyncio.CancelledError):
                    await task

                self.assertFalse(transport.retirement_confirmed)
                self.assertIs(transport.pending_owner, owner)
                self.assertTrue(writer.pending)
                self.assertFalse(writer.task.cancelled())
                self.assertEqual([b"first"], received)
                self.assertTrue(client.closed and client.stream.closed)

                with self.assertRaises(ExchangeFailed):
                    await transport.exchange(httpx.Request("GET", "https://store.example/input"), maximum_bytes=1)
            finally:
                release.set()
                await transport.retire(owner=owner)

        self.assertFalse(writer.pending)
        self.assertIs(transport.last_failure.primary, failure)
        self.assertTrue(transport.retirement_confirmed)
