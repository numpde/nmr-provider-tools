"""Retained results publish through the shared proxy after producer exit."""

import asyncio
import tempfile
import threading
import unittest
import pathlib
from dataclasses import replace
from unittest.mock import Mock
from urllib.parse import urlsplit

from provider_core.api_config import api_settings_with_material
from provider_core.delivery_handoff import DeliveryHandoff
from provider_core.delivery_store import DeliveryQueue, QueueLimits
from provider_core.provider_proxy import ServicePolicy, ServiceProxyServer
from provider_core.shared_delivery_ipc import SharedDeliverySocket
from provider_core.shared_delivery_service import SharedDeliveryService
from provider_core.shared_delivery_config import SharedDeliveryConfiguration
from tests.fakes.api_tls import api_tls_peer, verify_signed_request
from tests.fakes.attempts import fail_response
from tests.fakes.credential import document, encoded
from tests.fakes.delivery import outcome


class SharedDeliveryServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_reload_shortens_existing_backoff_and_preserves_exact_body(self):
        delivery_outcome = outcome()

        async def response(_request_head, _body):
            if len(peer.requests) == 1:
                peer.response_status = 429

                return b"retry"

            peer.response_status = 200

            return fail_response(
                execution_attempt_ref=delivery_outcome.execution_attempt_ref,
                failure_code="provider_interrupted",
                failure_message="SCIENTIFIC_PAYLOAD_NEEDLE"
            )

        async with api_tls_peer("success", response_factory=response) as peer:
            delivery_outcome = replace(delivery_outcome, api_origin=peer.origin)
            ca = (pathlib.Path(peer.scratch.name) / "cert.pem").read_bytes()
            credential = encoded(document(principal_ref="provider:test"))

            fields = {
                "origin": peer.origin,
                "profile": "dev-local",
                "topology": "dev-local",
                "provider_ref": "provider:test",
                "exchange_seconds": 2,
                "retirement_seconds": 1,
                "credential_file": "/gone/key",
                "ca_file": "/gone/ca"
            }

            startup_file_contents = {
                fields["credential_file"]: credential,
                fields["ca_file"]: ca,
            }

            (_, _, material) = api_settings_with_material(
                fields,
                lambda startup_file_path, **_file_read_options: startup_file_contents[startup_file_path]
            )

            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)

                (root / "state").mkdir(mode=0o700)
                (root / "ipc").mkdir(mode=0o700)
                config = root / "settings.toml"

                def settings(delay):
                    return ((
                        f'[outbox]\n'
                        f'provider_items = 4\n'
                        f'provider_bytes = 16384\n'
                        f'total_items = 8\n'
                        f'total_bytes = 32768\n'
                        f'retry_initial_seconds = {delay}\n'
                        f'retry_max_seconds = {delay}\n'
                        f'log_level = "INFO"\n'
                    ))

                config.write_text(settings(60))
                limits = QueueLimits(4, 16384, 8, 32768)
                queue = DeliveryQueue(root / "state", limits=limits)

                queue.enqueue_handoff(DeliveryHandoff(delivery_outcome, material))
                queue.close()
                policy = ServicePolicy.admit("mapped", [urlsplit(peer.origin).netloc], ["127.0.0.1=127.0.0.1"])

                with ServiceProxyServer(root / "proxy.sock", "lo", policy, status_directory=root) as proxy:
                    thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.01})

                    thread.start()
                    (retry, published) = (asyncio.Event(), asyncio.Event())

                    class Notices:
                        def configure_reporting(self, _reporting):
                            pass

                        def __call__(self, _error, facts):
                            if facts["event"] == "delivery_retry":
                                retry.set()

                            if facts["event"] == "delivery_published":
                                published.set()

                    service = SharedDeliveryService(
                        root / "state",
                        limits=limits,
                        socket=SharedDeliverySocket(root / "ipc/http.sock", None),
                        proxy_socket=root / "proxy.sock",
                        ipc_io_timeout_seconds=2,
                        retry_initial_seconds=60,
                        retry_max_seconds=60,
                        on_notice=Notices(),
                        diagnostic_status=Mock(),
                        live_configuration=SharedDeliveryConfiguration(config)
                    )

                    task = asyncio.create_task(service.run())

                    try:
                        await asyncio.wait_for(retry.wait(), 5)
                        replacement = root / "replacement.toml"

                        replacement.write_text(settings(0.01))
                        replacement.replace(config)
                        service.next_reload = 0

                        service._reload()
                        await asyncio.wait_for(published.wait(), 3)
                        self.assertEqual(peer.request_bodies, [delivery_outcome.body, delivery_outcome.body])
                    finally:
                        service.request_stop()
                        await asyncio.wait_for(task, 5)
                        await asyncio.to_thread(proxy.shutdown)
                        await asyncio.to_thread(thread.join, 2)

    async def test_restart_uses_each_rows_retained_key_and_ca_through_proxy(self):
        delivery_outcomes = [outcome(), outcome(suffix="1")]

        async def response(_request_head, _body):
            delivery_outcome = delivery_outcomes[len(peer.requests) - 1]

            return fail_response(
                execution_attempt_ref=delivery_outcome.execution_attempt_ref,
                failure_code="provider_interrupted",
                failure_message="SCIENTIFIC_PAYLOAD_NEEDLE"
            )

        async with api_tls_peer("success", response_factory=response) as peer:
            delivery_outcomes = [replace(delivery_outcome, api_origin=peer.origin) for delivery_outcome in delivery_outcomes]
            ca = (pathlib.Path(peer.scratch.name) / "cert.pem").read_bytes()
            (materials, keys) = ([], [])

            for _ in delivery_outcomes:
                credential = encoded(document(principal_ref="provider:test"))

                fields = {
                    "origin": peer.origin,
                    "profile": "dev-local",
                    "topology": "dev-local",
                    "provider_ref": "provider:test",
                    "exchange_seconds": 2,
                    "retirement_seconds": 1,
                    "credential_file": "/gone/key",
                    "ca_file": "/gone/ca"
                }

                startup_file_contents = {
                    fields["credential_file"]: credential,
                    fields["ca_file"]: ca,
                }

                (settings, _, material) = api_settings_with_material(
                    fields,
                    lambda startup_file_path, **_file_read_options: startup_file_contents[startup_file_path]
                )

                materials.append(material)
                keys.append(settings.identity.private_key)

            with tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)

                (root / "state").mkdir(mode=0o700)
                (root / "ipc").mkdir(mode=0o700)
                limits = QueueLimits(4, 16384, 8, 32768)
                queue = DeliveryQueue(root / "state", limits=limits)

                for (delivery_outcome, material) in zip(delivery_outcomes, materials):
                    queue.enqueue_handoff(DeliveryHandoff(delivery_outcome, material))

                queue.close()
                authority = urlsplit(peer.origin).netloc
                policy = ServicePolicy.admit("mapped", [authority], ["127.0.0.1=127.0.0.1"])

                with ServiceProxyServer(root / "proxy.sock", "lo", policy, status_directory=root) as proxy:
                    thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.01})

                    thread.start()
                    published = asyncio.Event()
                    notices = []

                    def notice(error, facts):
                        notices.append((error, facts))

                        if sum((event[1]["event"] == "delivery_published") for event in notices) == 2:
                            published.set()

                    service = SharedDeliveryService(
                        root / "state",
                        limits=limits,
                        socket=SharedDeliverySocket(root / "ipc/http.sock", None),
                        proxy_socket=root / "proxy.sock",
                        ipc_io_timeout_seconds=2,
                        retry_initial_seconds=0.01,
                        retry_max_seconds=0.02,
                        on_notice=notice,
                        diagnostic_status=Mock()
                    )

                    task = asyncio.create_task(service.run())

                    try:
                        await asyncio.wait_for(published.wait(), 5)

                        for (request_head, delivery_outcome, key) in zip(peer.requests, delivery_outcomes, keys):
                            verify_signed_request(request_head, delivery_outcome.body, origin=peer.origin, key=key)

                        self.assertEqual(peer.request_bodies, [delivery_outcome.body for delivery_outcome in delivery_outcomes])
                        self.assertEqual(service.queue.inventory(peer.origin, "provider:test"), [])
                    finally:
                        service.request_stop()
                        await asyncio.wait_for(task, 5)
                        await asyncio.to_thread(proxy.shutdown)
                        await asyncio.to_thread(thread.join, 2)

                    self.assertTrue(service.retirement_confirmed)
