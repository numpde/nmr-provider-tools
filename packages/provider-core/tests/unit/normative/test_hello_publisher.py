"""One aggregate publisher replaces stale availability without replaying it."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpcore

from provider_core.api_errors import ApiFailure
from provider_core.hello_publisher import HelloPublisher, fixed_hello_retry_policy
from provider_core.process_status import last_accepted_hello
from provider_core.transport import ExchangeFailed
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from tests.fakes.api import Transport, api, reply, response_headers
from tests.fakes.hello import EXAMPLE_PROVIDER_DESCRIPTION, receipt


class HelloPublisherTests(unittest.IsolatedAsyncioTestCase):
    def test_fixed_retry_policy_uses_bound_api_permission_and_keeps_the_original_refusal(self) -> None:
        hello_api = api(Transport(), "https://api.example")
        failure = ApiFailure("publish Hello", "Fixture refusal")
        retry = fixed_hello_retry_policy(hello_api, retry_seconds=0.037)

        for authorized in (False, True):
            with (
                self.subTest(authorized=authorized),
                patch.object(hello_api, "can_refresh_hello", return_value=authorized) as permission,
            ):
                if authorized:
                    self.assertEqual(0.037, retry(failure))
                else:
                    with self.assertRaises(ApiFailure) as caught:
                        retry(failure)

                    self.assertIs(caught.exception, failure)

                permission.assert_called_once_with(failure)

    def publisher(self, transport, offerings, stopping, *, description=EXAMPLE_PROVIDER_DESCRIPTION, **policy):
        return HelloPublisher(
            api(transport, "https://api.example"),
            provider_ref="provider:example",
            display_name="Test provider",
            description=description,
            offerings=offerings,
            stopping=stopping,
            **policy,
        )

    def kinds(self, transport: Transport) -> list[list[str]]:
        return [
            [
                offering["analysis_kind_ref"]
                for offering in json.loads(request.content)["analysis_offerings"]
            ]
            for (request, _maximum_bytes) in transport.calls
        ]

    async def test_last_accepted_inventory_survives_failed_refresh_and_tracks_immediate_withdrawal(self) -> None:
        """A retained acceptance is evidence only for this process and principal."""
        advertised = (AnalysisOffering("first", "PRIVATE"), AnalysisOffering("second", "PRIVATE"))
        transport = Transport(reply(receipt()), reply(receipt()), reply(b"invalid"), reply(receipt()))
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event())
        directory = Path(self.enterContext(TemporaryDirectory())) / "observations"

        with patch("provider_core.process_status.HELLO_DIRECTORY", directory):
            self.assertIsNone(last_accepted_hello(publisher.provider_ref))
            accepted = await publisher.refresh()
            expected = {"accepted_at": accepted.accepted_at.isoformat(), "offering_count": 2}

            self.assertEqual(expected, last_accepted_hello(publisher.provider_ref))
            self.assertIsNone(last_accepted_hello("provider:other"))
            advertised = advertised[:1]

            await publisher.refresh()
            expected["offering_count"] = 1

            with self.assertRaises(ApiFailure):
                await publisher.refresh()

            self.assertEqual(expected, last_accepted_hello(publisher.provider_ref))
            await publisher.withdraw()

            self.assertEqual(0, last_accepted_hello(publisher.provider_ref)["offering_count"])
            path = directory / "status.json"

            self.assertNotIn("PRIVATE", path.read_text())
            stale = json.loads(path.read_bytes())
            stale["start_ticks"] += 1

            path.write_text(json.dumps(stale))

            with self.assertLogs("provider_core.process_status", level="WARNING"):
                self.assertIsNone(last_accepted_hello(publisher.provider_ref))

    async def test_unwritable_observation_cannot_disrupt_acceptance_or_withdrawal(self) -> None:
        """The API receipt and the callback still establish the correct withdrawal duty."""
        advertised = (AnalysisOffering("first", "PRIVATE"),)
        transport = Transport(reply(receipt()), reply(receipt()))
        receipts = []
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event(), on_accepted=receipts.append)
        blocked = Path(self.enterContext(TemporaryDirectory())) / "blocked"

        blocked.write_text("untouched")

        with (
            patch("provider_core.process_status.HELLO_DIRECTORY", blocked),
            self.assertLogs("provider_core.process_status", level="WARNING"),
        ):
            await publisher.refresh()
            self.assertTrue(publisher.withdrawal_required)
            await publisher.withdraw()

        self.assertFalse(publisher.withdrawal_required)
        self.assertEqual(2, len(receipts))
        self.assertEqual("untouched", blocked.read_text())

    async def test_licensing_advisory_follows_newly_accepted_offerings(self) -> None:
        """Only uncovered offerings warrant a reminder, even across heartbeats."""

        advertised = (
            AnalysisOffering("linked", "See [the guide](https://example.org/guide)."),
            AnalysisOffering("weights", "Weights under CC BY 4.0."),
            AnalysisOffering("source", "Apache-2.0"),
            AnalysisOffering("restricted", "For non-commercial research."),
            AnalysisOffering("licensed", "Licensed under custom terms."),
            AnalysisOffering("permissive", "MIT"),
            AnalysisOffering("uncovered", "Submit PRIVATE_SAMPLE using http://"),
        )

        transport = Transport(reply(receipt()), reply(receipt()), reply(receipt()), reply(receipt()))
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event(), description="Independent methods")

        with self.assertLogs("provider_core.hello_publisher", level="WARNING") as licensing_warnings:
            await publisher.refresh()
            await publisher.refresh()
            advertised = (*advertised, AnalysisOffering("additional", "Further analysis"))

            await publisher.refresh()
            await publisher.withdraw()

        self.assertEqual(4, len(transport.calls))
        self.assertEqual(2, len(licensing_warnings.records))
        self.assertIn("uncovered", licensing_warnings.output[0])
        self.assertIn("additional", licensing_warnings.output[1])
        self.assertNotIn("PRIVATE_SAMPLE", "".join(licensing_warnings.output))

    async def test_only_a_verified_receipt_announces_acceptance_without_a_callback(self) -> None:
        advertised = (AnalysisOffering("first", "PRIVATE_DESCRIPTION"),)
        transport = Transport(reply(receipt(provider_ref="provider:other")), reply(receipt()))
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event())

        with self.assertNoLogs("provider_core.hello_publisher", level="INFO"):
            with self.assertRaises(ApiFailure):
                await publisher.refresh()

        with self.assertLogs("provider_core.hello_publisher", level="INFO") as accepted:
            receipt_time = (await publisher.refresh()).accepted_at

        self.assertEqual(1, len(accepted.records))
        self.assertIn(str(receipt_time), accepted.output[0])
        self.assertNotIn("PRIVATE_DESCRIPTION", accepted.output[0])

    async def test_provider_documentation_covers_all_offerings(self) -> None:
        """A general provider link suffices without a heading or dedicated licence page."""
        advertised = (AnalysisOffering("first", "One method"), AnalysisOffering("second", "Another method"))
        transport = Transport(reply(receipt()))
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event())

        with self.assertNoLogs("provider_core.hello_publisher", level="WARNING"):
            await publisher.refresh()

    async def test_prolonged_hello_outage_keeps_sparse_warnings_and_a_verified_receipt_with_callback(self) -> None:
        """Callbacks can reset policy state without hiding the server receipt."""
        advertised = (AnalysisOffering("first", "PRIVATE_DESCRIPTION"),)
        unavailable = reply(b"PRIVATE_RESPONSE", status=503)
        limited = reply(b"PRIVATE_RESPONSE", status=429)
        unavailable_count = 5
        transport = Transport(*([unavailable] * unavailable_count), *([limited] * 5), reply(receipt()))
        receipts = []
        publisher = self.publisher(transport, lambda: advertised, asyncio.Event(), on_accepted=receipts.append)
        publisher.retry_policy = fixed_hello_retry_policy(publisher.api, retry_seconds=2)
        publisher.pause = AsyncMock(return_value=False)

        with self.assertLogs("provider_core.hello_publisher", level="INFO") as messages:
            accepted = await publisher.refresh()

        self.assertEqual([accepted], receipts)
        self.assertEqual(10, publisher.pause.await_count)
        self.assertEqual(11, len(transport.calls))
        self.assertEqual(["WARNING"] * 5 + ["INFO"], [record.levelname for record in messages.records])

        for (failures, warning) in zip((1, 2, 4, 6, 8), messages.output[:-1], strict=True):
            self.assertIn(f"consecutive failures {failures}", warning)
            self.assertIn("503" if failures <= unavailable_count else "429", warning)

        self.assertIn(str(accepted.accepted_at), messages.output[-1])
        self.assertNotIn("PRIVATE", "".join(messages.output))

    async def test_worker_changes_during_send_replace_the_whole_snapshot_before_heartbeat(self) -> None:
        sent = asyncio.Event()
        acknowledge = asyncio.Event()
        stopping = asyncio.Event()

        offerings = (
            AnalysisOffering("first", "first"),
            AnalysisOffering("second", "second"),
            AnalysisOffering("independent", "independent"),
        )

        class DelayedTransport(Transport):
            async def exchange(self, request, **options):
                response = await super().exchange(request, **options)

                if len(self.calls) == 1:
                    sent.set()
                    await acknowledge.wait()
                else:
                    stopping.set()

                return response

        transport = DelayedTransport(reply(receipt()), reply(receipt()))
        publisher = self.publisher(transport, lambda: offerings, stopping)
        original = asyncio.create_task(publisher.run(refresh_seconds=3600, poll_seconds=3600))

        try:
            await asyncio.wait_for(sent.wait(), 1)

            # Both offerings on a lost host disappear from the replacement;
            # the independently available worker remains in the same snapshot.
            offerings = offerings[2:]

            acknowledge.set()
            await asyncio.wait_for(original, 1)
            self.assertEqual(self.kinds(transport), [["first", "second", "independent"], ["independent"]])
        finally:
            stopping.set()
            acknowledge.set()
            await original
            await publisher.retire()

    async def test_retry_samples_current_inventory_after_retiring_the_failed_exchange(self) -> None:
        stopping = asyncio.Event()

        offerings = (AnalysisOffering("first", "First worker"),)
        transport = Transport(reply(b"upstream unavailable", status=503), reply(receipt()))

        def retry(failure: ApiFailure) -> float:
            nonlocal offerings
            self.assertTrue(publisher.api.can_refresh_hello(failure))
            self.assertTrue(publisher.retirement_confirmed)
            offerings = ()

            return 0.001

        publisher = self.publisher(transport, lambda: offerings, stopping, description="Example", retry_policy=retry)

        try:
            with self.assertLogs("provider_core.hello_publisher", level="WARNING") as warnings:
                await publisher.refresh()

            self.assertEqual(1, len(warnings.records))
            self.assertIn("503", warnings.output[0])
            self.assertEqual(self.kinds(transport), [["first"], []])
            self.assertFalse(publisher.withdrawal_required)
        finally:
            await publisher.retire()

    async def test_stop_during_recovery_does_not_send_another_availability_snapshot(self) -> None:
        stopping = asyncio.Event()
        transport = Transport(reply(b"upstream unavailable", status=503), reply(receipt()))

        def retry(failure: ApiFailure) -> float:
            self.assertTrue(publisher.api.can_refresh_hello(failure))
            stopping.set()

            return 10

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            stopping,
            retry_policy=retry,
        )

        try:
            await asyncio.wait_for(publisher.refresh(), 1)
            self.assertEqual(len(transport.calls), 1)
            self.assertTrue(publisher.withdrawal_required)
            await publisher.withdraw()
            self.assertEqual(self.kinds(transport), [["first"], []])
        finally:
            await publisher.retire()

    async def test_retry_wait_preserves_nominal_cadence_and_server_floor(self) -> None:
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                offerings = (AnalysisOffering("first", "First worker"),)

                transport = Transport(
                    reply(
                        b"upstream unavailable",
                        status=503,
                        headers=(*response_headers(status=503), (b"retry-after", b"120")),
                    ),
                    reply(receipt()),
                )

                publisher = self.publisher(
                    transport,
                    lambda: offerings,
                    asyncio.Event(),
                    retry_policy=lambda failure: 60,
                )

                async def wait(seconds: float, *, minimum_delay_seconds: float | None) -> bool:
                    nonlocal offerings
                    self.assertTrue(publisher.retirement_confirmed)
                    self.assertEqual((seconds, minimum_delay_seconds), (60, 120))
                    offerings = ()

                    return interrupted

                try:
                    accepted = await publisher.refresh(retry_wait=wait)

                    # silent-defaults: allow-contract -- Interrupted retry has only the first snapshot; recovery sends the empty replacement.
                    expected = [["first"]] if interrupted else [["first"], []]

                    self.assertEqual(self.kinds(transport), expected)
                    self.assertEqual(accepted is None, interrupted)
                finally:
                    await publisher.retire()

    async def test_failed_retirement_leaves_original_owner_for_enclosing_cleanup(self) -> None:
        transport = Transport(reply(b"upstream unavailable", status=503), reply(receipt()))
        owner = object()
        pending = OSError("Fixture exchange cleanup remains unconfirmed")
        transport.retire = AsyncMock(side_effect=[pending, None])

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            asyncio.Event(),
            retry_policy=lambda failure: self.fail("Unretired exchange must not authorize retry"),
            owner=owner,
        )

        publish = publisher.api.publish_hello
        publisher.api.publish_hello = AsyncMock(wraps=publish)

        with self.assertRaises(OSError) as caught:
            await publisher.refresh()

        self.assertIs(caught.exception, pending)
        self.assertEqual(len(transport.calls), 1)
        self.assertIs(publisher.api.publish_hello.call_args.kwargs["owner"], owner)
        transport.retire.assert_awaited_once_with(owner=owner)
        await publisher.api.retire(owner=owner)
        self.assertEqual(transport.retire.await_count, 2)
        self.assertTrue(publisher.withdrawal_required)

    async def test_policy_refusal_preserves_the_failure_without_another_send(self) -> None:
        transport = Transport(ExchangeFailed("Unclassified transport failure"))
        rejected = []

        def retry_policy(failure: ApiFailure) -> float:
            self.assertFalse(publisher.api.can_refresh_hello(failure))
            rejected.append(failure)
            raise failure

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            asyncio.Event(),
            retry_policy=retry_policy,
        )

        try:
            with self.assertRaises(ApiFailure) as caught:
                await publisher.refresh()

            self.assertEqual(rejected, [caught.exception])
            self.assertEqual(len(transport.calls), 1)
            self.assertTrue(publisher.withdrawal_required)
        finally:
            await publisher.retire()

    async def test_lost_withdrawal_reply_retains_the_duty_until_confirmed(self) -> None:
        transport = Transport(reply(receipt()), ExchangeFailed("Withdrawal acknowledgement lost"), reply(receipt()))

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            asyncio.Event(),
        )

        try:
            await publisher.refresh()

            with self.assertRaises(ApiFailure):
                await publisher.withdraw()

            self.assertTrue(publisher.withdrawal_required)
            await publisher.withdraw()
            self.assertFalse(publisher.withdrawal_required)
            self.assertEqual(self.kinds(transport), [["first"], [], []])
        finally:
            await publisher.retire()

    async def test_withdrawal_retries_one_fresh_empty_snapshot_after_settled_transient_failure(self) -> None:
        for transient_failure in (
            reply(b"upstream unavailable", status=503),
            ExchangeFailed("CONNECT failed", primary=httpcore.ProxyError("private refusal"), proxy_connect_status=502),
        ):
            with self.subTest(transient_failure=type(transient_failure).__name__):
                stopping = asyncio.Event()
                transport = Transport(reply(receipt()), transient_failure, reply(receipt()))

                def retry(failure: ApiFailure) -> float:
                    self.assertTrue(publisher.api.can_refresh_hello(failure))
                    self.assertTrue(publisher.retirement_confirmed)
                    self.assertEqual(2, len(transport.calls))

                    return 1.0

                publisher = self.publisher(
                    transport,
                    lambda: (AnalysisOffering("first", "First worker"),),
                    stopping,
                    retry_policy=retry,
                )

                try:
                    await publisher.refresh()
                    stopping.set()

                    with patch("provider_core.hello_publisher.asyncio.sleep", new_callable=AsyncMock) as pacing:
                        await publisher.withdraw()
                        pacing.assert_awaited_once_with(1.0)

                    self.assertEqual([["first"], [], []], self.kinds(transport))
                    self.assertFalse(publisher.withdrawal_required)
                finally:
                    await publisher.retire()

    async def test_withdrawal_retry_is_bounded_and_preserves_unconfirmed_duty(self) -> None:
        for (server_delay, second_failure) in ((None, True), ("1", False), ("30", False)):
            with self.subTest(server_delay=server_delay, second_failure=second_failure):
                headers = response_headers(status=503)

                if server_delay is not None:
                    headers = (*headers, (b"retry-after", server_delay.encode()))

                transport = Transport(
                    reply(receipt()),
                    reply(b"unavailable", status=503, headers=headers),
                    reply(b"unavailable", status=503) if second_failure else reply(receipt()),
                    reply(receipt()),
                )

                def retry(failure: ApiFailure) -> float:
                    if publisher.api.can_refresh_hello(failure):
                        return 1.0

                    raise failure

                publisher = self.publisher(
                    transport,
                    lambda: (AnalysisOffering("first", "First worker"),),
                    asyncio.Event(),
                    retry_policy=retry,
                )

                try:
                    await publisher.refresh()
                    publisher.stopping.set()

                    with patch("provider_core.hello_publisher.asyncio.sleep", new_callable=AsyncMock) as pacing:
                        if second_failure or (server_delay == "30"):
                            with self.assertRaises(ApiFailure):
                                await publisher.withdraw()

                            self.assertTrue(publisher.withdrawal_required)
                        else:
                            await publisher.withdraw()
                            self.assertFalse(publisher.withdrawal_required)

                        if server_delay == "30":
                            pacing.assert_not_awaited()
                            self.assertEqual(2, len(transport.calls))
                        else:
                            pacing.assert_awaited_once_with(1.0)
                            self.assertEqual(3, len(transport.calls))
                finally:
                    await publisher.retire()

    async def test_withdrawal_policy_refusal_does_not_retry_unclassified_failure(self) -> None:
        transport = Transport(reply(receipt()), ExchangeFailed("Unclassified withdrawal failure"), reply(receipt()))

        def retry(failure: ApiFailure) -> float:
            self.assertFalse(publisher.api.can_refresh_hello(failure))
            raise failure

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            asyncio.Event(),
            retry_policy=retry,
        )

        try:
            await publisher.refresh()
            publisher.stopping.set()

            with patch("provider_core.hello_publisher.asyncio.sleep", new_callable=AsyncMock) as pacing:
                with self.assertRaises(ApiFailure):
                    await publisher.withdraw()

                pacing.assert_not_awaited()

            self.assertEqual(2, len(transport.calls))
            self.assertTrue(publisher.withdrawal_required)
        finally:
            await publisher.retire()

    async def test_withdrawal_retry_keeps_unretired_original_exchange_for_outer_cleanup(self) -> None:
        transport = Transport(reply(receipt()), reply(b"unavailable", status=503), reply(receipt()))
        retirement_failure = OSError("Original withdrawal exchange remains owned")
        transport.retire = AsyncMock(side_effect=[None, retirement_failure, None])

        publisher = self.publisher(
            transport,
            lambda: (AnalysisOffering("first", "First worker"),),
            asyncio.Event(),
            retry_policy=lambda _failure: self.fail("An unretired exchange cannot authorize another withdrawal"),
        )

        try:
            await publisher.refresh()

            with self.assertRaises(OSError) as caught:
                await publisher.withdraw()

            self.assertIs(retirement_failure, caught.exception)
            self.assertEqual(2, len(transport.calls))
            self.assertTrue(publisher.withdrawal_required)
        finally:
            await publisher.retire()

        self.assertEqual(3, transport.retire.await_count)
