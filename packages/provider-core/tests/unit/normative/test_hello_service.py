"""Standalone publication withdraws actual availability before relinquishing custody."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from provider_core.api_errors import ApiFailure
from provider_core.hello_publisher import HelloPublisher, HelloService
from provider_core.job_service import serve_provider
from provider_core.lifetime import ProviderLifetime
from provider_core.transport import ExchangeFailed
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from tests.fakes.api import Transport, api, reply
from tests.fakes.hello import EXAMPLE_PROVIDER_DESCRIPTION, receipt


class HelloServiceTests(unittest.IsolatedAsyncioTestCase):
    def publisher(self, transport, stopping, **callbacks):
        return HelloPublisher(
            api(transport, 'https://api.example'),
            provider_ref='provider:example',
            display_name='Publication only',
            description=EXAMPLE_PROVIDER_DESCRIPTION,
            offerings=lambda: (AnalysisOffering('spectrum', 'Spectrum analysis'),),
            stopping=stopping,
            **callbacks,
        )

    def offerings(self, transport):
        return [json.loads(request.content)['analysis_offerings'] for request, _ in transport.calls]

    async def test_stop_withdraws_the_accepted_offering_and_retires_its_exact_exchange_owner(self):
        stopping = asyncio.Event()
        transport = Transport(reply(receipt()), reply(receipt()))
        publisher = self.publisher(transport, stopping, on_accepted=lambda _: stopping.set())
        await HelloService(publisher, 3600, 3600).serve()
        snapshots = self.offerings(transport)
        self.assertEqual([len(value) for value in snapshots], [1, 0])
        self.assertFalse(publisher.withdrawal_required)
        self.assertTrue(publisher.retirement_confirmed)

    async def test_failed_initial_reply_still_withdraws_uncertain_availability_and_preserves_the_original(self):
        stopping = asyncio.Event()
        transport = Transport(ExchangeFailed('Initial acknowledgement lost'), reply(receipt()))
        failures = []
        def refuse(failure):
            failures.append(failure)
            raise failure
        publisher = self.publisher(transport, stopping, retry_policy=refuse)
        with self.assertRaises(ApiFailure) as caught:
            await HelloService(publisher, 3600, 3600).serve()
        self.assertEqual(failures, [caught.exception])
        self.assertEqual([len(value) for value in self.offerings(transport)], [1, 0])
        self.assertFalse(publisher.withdrawal_required)
        self.assertTrue(publisher.retirement_confirmed)

    async def test_cancellation_joins_the_original_exchange_before_withdrawal(self):
        entered, release = asyncio.Event(), asyncio.Event()
        class DelayedTransport(Transport):
            pending = None
            async def first_exchange(self, request, options):
                result = await super().exchange(request, **options)
                entered.set()
                await release.wait()
                return result
            async def exchange(self, request, **options):
                if self.pending is None:
                    self.pending = asyncio.create_task(self.first_exchange(request, options))
                    return await asyncio.shield(self.pending)
                return await super().exchange(request, **options)
            async def retire(self, **options):
                if self.pending is not None:
                    await asyncio.shield(self.pending)
                await super().retire(**options)
        transport = DelayedTransport(reply(receipt()), reply(receipt()))
        publisher = self.publisher(transport, asyncio.Event())
        task = asyncio.create_task(HelloService(publisher, 3600, 3600).serve())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done(), 'Cancellation abandoned the original exchange before it settled')
            self.assertEqual(len(transport.calls), 1)
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
            self.assertEqual([len(value) for value in self.offerings(transport)], [1, 0])
            self.assertFalse(publisher.withdrawal_required)
            self.assertTrue(publisher.retirement_confirmed)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await publisher.retire()

    async def test_failed_withdrawal_and_final_retirement_preserve_both_causes_and_the_duty(self):
        withdrawal = OSError('Original exchange retirement failed')
        final = PermissionError('Final exchange retirement failed')
        class RefusingRetirement(Transport):
            refusals = [withdrawal, final]
            async def retire(self, **options):
                if self.refusals:
                    raise self.refusals.pop(0)
                await super().retire(**options)
        stopping = asyncio.Event()
        transport = RefusingRetirement(reply(receipt()), reply(receipt()))
        publisher = self.publisher(transport, stopping, on_accepted=lambda _: stopping.set())
        with self.assertRaises(ExceptionGroup) as caught:
            await HelloService(publisher, 3600, 3600).serve()
        self.assertEqual(caught.exception.exceptions, (withdrawal, final))
        self.assertTrue(publisher.withdrawal_required)
        self.assertEqual([len(value) for value in self.offerings(transport)], [1])
        await publisher.withdraw()
        await publisher.retire()
        self.assertFalse(publisher.withdrawal_required)
        self.assertTrue(publisher.retirement_confirmed)

    async def test_provider_exclusion_is_retained_when_withdrawal_is_not_acknowledged(self):
        stopping = asyncio.Event()
        transport = Transport(reply(receipt()), ExchangeFailed('Withdrawal acknowledgement lost'), reply(receipt()))
        publisher = self.publisher(transport, stopping, on_accepted=lambda _: stopping.set())
        @asynccontextmanager
        async def resources():
            yield publisher
        with TemporaryDirectory() as directory:
            lifetime = ProviderLifetime(Path(directory))
            try:
                with self.assertRaises(ApiFailure):
                    await serve_provider(
                        lifetime=lifetime, resources=resources(),
                        new_service=lambda original, **_: HelloService(original, 3600, 3600), diagnostic_secrets=(),
                    )
                with self.assertRaises(BlockingIOError):
                    ProviderLifetime(Path(directory)).open()
                self.assertTrue(publisher.withdrawal_required)
                self.assertTrue(publisher.retirement_confirmed)
            finally:
                await publisher.withdraw()
                await publisher.retire()
                lifetime.close()
