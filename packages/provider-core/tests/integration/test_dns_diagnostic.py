"""Qualify the diagnostic caller against installed CONNECT/DNS/TLS owners."""

import asyncio
import json
import os
import importlib
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from unittest.mock import patch
from urllib.parse import urlsplit

from provider_core import bound_http_proxy
from tests.fakes.tls_peer import TlsPeer, expect_optional_certificate_rejection_reset
from tests.integration import test_provider_proxy_health as health_fixtures


class FaultDns(health_fixtures.LoopbackDns):
    """Change only a private responder; never patch the resolver under test."""

    def __init__(self, fault: str) -> None:
        super().__init__()
        self.fault = fault
        self.received = []
        self.pending = []

    def datagram_received(self, query: bytes, requester: tuple) -> None:
        self.received.append(query)

        if (self.fault == "drop_both") or ((self.fault == "drop_first") and (len(self.received) == 1)):
            return

        if self.fault == "invalid":
            self.dns_transport.sendto(query[:2] + b"invalid", requester)
        elif self.fault == "late":
            self.pending.append(asyncio.get_running_loop().call_later(3.2, super().datagram_received, query, requester))
        else:
            super().datagram_received(query, requester)


@asynccontextmanager
async def private_dns(responder: FaultDns) -> AsyncIterator[None]:
    (transport, _) = await (
        asyncio
        .get_running_loop()
        .create_datagram_endpoint(
            lambda: responder,
            local_addr=("127.0.0.1", 0)
        )
    )

    try:
        with (
            patch.object(bound_http_proxy, "_dns_servers", return_value=("127.0.0.1",)),
            patch.object(bound_http_proxy.dns_adapter, "PORT", transport.get_extra_info("sockname")[1]),
        ):
            yield
    finally:
        for handle in responder.pending:
            handle.cancel()

        transport.close()
        await asyncio.wait_for(responder.closed.wait(), 2)


class DnsDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    def test_diagnostic_admits_the_rendered_proxy_owner_and_refuses_the_outbox(self) -> None:
        with patch.object(sys, "path", ["/workspace", *sys.path]):
            renderer = importlib.import_module("operations.delivery.image.delivery_deployment")
            diagnostic = importlib.import_module("operations.delivery.diagnose_dns")

        for project in ("joint", "another-delivery"):
            with self.subTest(project=project), tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                settings = root / "settings.toml"

                settings.write_text(f'''[deployment]
project="{project}"
uid={os.geteuid()}
proxy_uid={os.geteuid() + 1}
gid={os.getegid()}
request_seconds=10
[proxy]
interface="lo"
max_connections=32
log_level="INFO"
[proxy.destinations."api.example.invalid:443"]
[outbox]
provider_items=8
provider_bytes=8192
total_items=32
total_bytes=32768
retry_initial_seconds=1
retry_max_seconds=30
log_level="INFO"
''')

                resolver = root / "resolv.conf"

                resolver.write_text("nameserver 192.0.2.53\n")

                rendered = renderer.render_shared(
                    definition_path=settings,
                    settings_source=settings,
                    image="sha256:" + "a" * 64,
                    resolver_file=resolver,
                )

                proxy = rendered["proxy"]["services"]["proxy"]

                record = {
                    "Id": "b" * 64,
                    "Config": {"User": proxy["user"], "Labels": proxy["labels"]},
                    "State": {"Running": True},
                    "HostConfig": {"NetworkMode": proxy["network_mode"]},
                }

                with (
                    patch.object(diagnostic, "command", return_value=record["Id"]),
                    patch.object(diagnostic, "inspect", return_value=record),
                ):
                    self.assertIs(record, diagnostic.select_proxy(["fixture-engine"], project))
                    outbox = rendered["outbox"]["services"]["delivery"]
                    record["Config"]["Labels"] = outbox["labels"]

                    with self.assertRaisesRegex(ValueError, "different delivery owner"):
                        diagnostic.select_proxy(["fixture-engine"], project)

    async def exercise(self, fault: str, *, trust: bool = True) -> tuple[dict, list[bytes]]:
        # Reuse the maintained proxy fixture, including its explicit worker joins.
        fixtures = health_fixtures.SharedProxyHealthTests()

        responder = FaultDns(fault)

        async with TlsPeer("success") as peer:
            with tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                configuration = fixtures.configuration(root, [fixtures.destination(peer, mapped=False)])

                async with private_dns(responder), fixtures.proxy(root, configuration):
                    arguments = [
                        sys.executable,
                        "-I",
                        "-B",
                        "/workspace/operations/delivery/dns_probe.py",
                        "probe",
                        "--host",
                        "localhost",
                        "--port",
                        str(urlsplit(peer.origin).port),
                        "--socket",
                        str(root / "proxy.sock"),
                        "--timeout",
                        "5",
                    ]

                    if trust:
                        arguments.extend(("--ca-file", str(pathlib.Path(peer.scratch.name) / "cert.pem")))

                    with expect_optional_certificate_rejection_reset():
                        completed = await asyncio.to_thread(
                            subprocess.run,
                            arguments,
                            capture_output=True,
                            text=True,
                            timeout=7,
                            check=False
                        )

                        await asyncio.sleep(0.05)

                    self.assertEqual(
                        0,
                        completed.returncode,
                        f"{completed.returncode=} should allow a diagnostic result: {completed.stderr=}",
                    )

                    report = json.loads(completed.stdout)

                    self.assertEqual([], peer.requests, f"{peer.requests=} should contain no HTTP requests")
                    self.assertEqual(0, report["http_requests_sent"])
                    self.assertGreaterEqual(report["monotonic_ended_ns"], report["monotonic_started_ns"])

                    if fault == "late":
                        await asyncio.sleep(0.3)

                    return (report, responder.received)

    async def test_first_lost_reply_recovers_on_the_same_question(self) -> None:
        (report, questions) = await self.exercise("drop_first")

        self.assertEqual("ready", report["status"])
        self.assertEqual(2, len(questions), f"{questions=} should contain the initial question and one retransmission")
        self.assertEqual(questions[0], questions[1])

    async def test_absent_late_and_invalid_dns_fail_at_connect(self) -> None:
        for fault in ("drop_both", "late", "invalid"):
            with self.subTest(fault=fault):
                (report, questions) = await self.exercise(fault)

                self.assertEqual("failed", report["status"])
                self.assertEqual("connect", report["phase"])
                self.assertEqual(502, report["connect_status"])
                self.assertTrue(questions, f"{questions=} should exercise the bound DNS owner")

    async def test_dns_success_does_not_hide_tls_failure(self) -> None:
        (report, questions) = await self.exercise("success", trust=False)

        self.assertTrue(questions)
        self.assertEqual("failed", report["status"])
        self.assertEqual("tls", report["phase"])
        self.assertEqual(200, report["connect_status"])
        self.assertEqual("SSLCertVerificationError", report["error_type"])
