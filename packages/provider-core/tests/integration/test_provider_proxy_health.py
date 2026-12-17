"""Shared proxy health verifies each granted TLS identity through its Unix socket.

All destinations and DNS answers are loopback fixtures. These checks exercise
installed CONNECT, DNS and TLS owners; they do not contact a model or API Job.
"""

import asyncio
from contextlib import asynccontextmanager
import json
import pathlib
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx

from provider_core import bound_http_proxy, provider_proxy
from provider_core.transport import HttpTransport
from tests.fakes.api_tls import api_tls_peer
from tests.fakes.tls_peer import TlsPeer, expect_optional_certificate_rejection_reset

# HTTP CONNECT responses end before tunnel bytes begin.
# repo-check: allow-module-constant
END_OF_CONNECT_HEADERS = (
    b"\r\n"
    b"\r\n"
)


class LoopbackDns(asyncio.DatagramProtocol):
    """Answer the actual resolver's finite UDP question with one local address."""

    def __init__(self):
        self.queries = []
        self.closed = asyncio.Event()

    def connection_made(self, dns_transport):
        self.dns_transport = dns_transport

    def datagram_received(self, dns_query, requester_address):
        self.queries.append(dns_query)
        transaction = struct.unpack_from("!H", dns_query)[0]

        dns_answer = (
            struct.pack("!HHHHHH", transaction, 0x8180, 1, 1, 0, 0)
            + dns_query[12:]
            + b"\xc0\x0c"
            + struct.pack("!HHIH", 1, 1, 30, 4)
            + socket.inet_aton("127.0.0.1")
        )

        self.dns_transport.sendto(dns_answer, requester_address)

    def connection_lost(self, _connection_error):
        self.closed.set()


class SharedProxyHealthTests(unittest.IsolatedAsyncioTestCase):
    # silent-defaults: allow-contract -- Loopback fixtures default to eight slots and a two-second health budget.
    def configuration(self, probe_directory, destinations, *, connections=8, health_timeout=2):
        config_path = probe_directory / "settings.toml"

        configuration_lines = [
            "[proxy]",
            'interface="lo"',
            f"max_connections={connections}",
            f"health_timeout_seconds={health_timeout}",
            "max_admission_delay_seconds=0",
            'log_level="INFO"',
            "[proxy.destinations]",
        ]

        for (authority_text, connect_address, public_ca_path) in destinations:
            configuration_lines.append(f"[proxy.destinations.{json.dumps(authority_text)}]")

            if connect_address is not None:
                configuration_lines.append(f"connect_address={json.dumps(connect_address)}")

            if public_ca_path is not None:
                configuration_lines.append(f"ca_file={json.dumps(str(public_ca_path))}")

        config_path.write_text("\n".join(configuration_lines) + "\n")

        return config_path

    @asynccontextmanager
    async def dns(self):
        dns_responder = LoopbackDns()

        (dns_transport, _) = await (
            asyncio
            .get_running_loop()
            .create_datagram_endpoint(
                lambda: dns_responder,
                local_addr=("127.0.0.1", 0)
            )
        )

        dns_port = dns_transport.get_extra_info("sockname")[1]

        try:
            with (
                patch.object(bound_http_proxy, "_dns_servers", return_value=("127.0.0.1",)),
                patch.object(bound_http_proxy.dns_adapter, "PORT", dns_port),
            ):
                yield dns_responder
        finally:
            dns_transport.close()
            await asyncio.wait_for(dns_responder.closed.wait(), 2)

    @asynccontextmanager
    async def proxy(self, probe_directory, config_path):
        proxy_workers = []

        class ObservedProxy(provider_proxy.ServiceProxyServer):
            def process_request_thread(self, client_socket, client_address):
                proxy_workers.append(threading.current_thread())
                super().process_request_thread(client_socket, client_address)

        live_configuration = provider_proxy.LiveProxyConfiguration(config_path)
        admitted_settings = live_configuration.read()

        with ObservedProxy(
            probe_directory / "proxy.sock",
            admitted_settings.interface,
            admitted_settings.policy,
            status_directory=probe_directory,
            live_configuration=live_configuration,
        ) as proxy_server:
            live_configuration.apply(proxy_server, admitted_settings)
            proxy_listener = threading.Thread(target=proxy_server.serve_forever, kwargs={"poll_interval": 0.01})

            proxy_listener.start()

            try:
                yield proxy_server
            finally:
                await asyncio.to_thread(proxy_server.shutdown)
                await asyncio.to_thread(proxy_listener.join, 2)

                for proxy_worker in proxy_workers:
                    await asyncio.to_thread(proxy_worker.join, 2)

                self.assertFalse(proxy_listener.is_alive())
                self.assertTrue(all(not proxy_worker.is_alive() for proxy_worker in proxy_workers))

    async def health(self, probe_directory, config_path):
        health_process = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                "-B",
                "-m",
                "provider_core.provider_proxy",
                "health",
                "--live-config",
                str(config_path),
                "--socket",
                str(probe_directory / "proxy.sock"),
                "--status-directory",
                str(probe_directory),
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertIn(health_process.returncode, (0, 1), health_process.stderr)

        return (health_process.returncode, json.loads(health_process.stdout))

    def destination(self, tls_peer, *, mapped):
        tls_port = urlsplit(tls_peer.origin).port

        # silent-defaults: allow-contract -- A mapped fixture uses loopback; an unmapped fixture exercises the actual DNS owner.
        return (
            f"localhost:{tls_port}",
            "127.0.0.1" if mapped else None,
            pathlib.Path(tls_peer.scratch.name) / "cert.pem",
        )

    async def test_invalid_atomic_configuration_keeps_actual_liveness_and_rejects_readiness(self):
        async with TlsPeer("success") as tls_peer:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)
                config_path = self.configuration(probe_directory, [self.destination(tls_peer, mapped=True)])

                async with self.proxy(probe_directory, config_path) as proxy_server:
                    admitted_policy = proxy_server.policy
                    replacement_path = probe_directory / "replacement.toml"

                    replacement_path.write_text("[proxy\n")
                    replacement_path.replace(config_path)
                    proxy_server.live_configuration.next_poll = 0

                    await asyncio.to_thread(proxy_server.live_configuration.refresh, proxy_server)
                    self.assertIs(admitted_policy, proxy_server.policy)

                    tls_authority = f"localhost:{urlsplit(tls_peer.origin).port}"
                    (tunnel_reader, tunnel_writer) = await asyncio.open_unix_connection(probe_directory / "proxy.sock")

                    try:
                        connect_request = f"CONNECT {tls_authority} HTTP/1.1".encode("ascii") + END_OF_CONNECT_HEADERS

                        tunnel_writer.write(connect_request)
                        await tunnel_writer.drain()
                        connect_response = await asyncio.wait_for(tunnel_reader.readuntil(END_OF_CONNECT_HEADERS), 1)

                        self.assertIn(b"200", connect_response)
                        trust = ssl.create_default_context(cafile=str(pathlib.Path(tls_peer.scratch.name) / "cert.pem"))

                        await asyncio.wait_for(tunnel_writer.start_tls(trust, server_hostname="localhost"), 1)
                    finally:
                        tunnel_writer.close()
                        await tunnel_writer.wait_closed()

                    (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                    self.assertEqual(1, health_exit_code)
                    self.assertFalse(health_report["ready"])
                    self.assertEqual({"status": "ready"}, health_report["liveness"])
                    self.assertEqual("TOMLDecodeError", health_report["configuration_error_type"])
                    self.assertEqual([], health_report["destinations"])

                    missing_status_report = await asyncio.to_thread(
                        provider_proxy.health,
                        config_path,
                        probe_directory / "proxy.sock",
                        probe_directory / "absent-status",
                    )

                    self.assertFalse(missing_status_report["ready"])

                    self.assertEqual(
                        {"status": "failed", "error_type": "FileNotFoundError"},
                        missing_status_report["liveness"]
                    )

                    self.assertEqual("TOMLDecodeError", missing_status_report["configuration_error_type"])
                    self.assertEqual([], missing_status_report["destinations"])

                self.assertEqual(["localhost"], tls_peer.server_names)
                self.assertEqual([], tls_peer.requests)

    async def test_empty_destination_grant_is_not_reported_as_upstream_ready(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            probe_directory = pathlib.Path(temporary_directory)
            config_path = self.configuration(probe_directory, [])

            async with self.proxy(probe_directory, config_path):
                (health_exit_code, health_report) = await self.health(probe_directory, config_path)

            self.assertEqual(1, health_exit_code)
            self.assertFalse(health_report["ready"])
            self.assertEqual([], health_report["destinations"])

    async def test_health_checks_mapped_api_and_dns_model_tls_without_http(self):
        async with TlsPeer("success") as api_peer, TlsPeer("success") as model_peer, self.dns() as dns:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)
                destinations = [self.destination(api_peer, mapped=True), self.destination(model_peer, mapped=False)]
                config_path = self.configuration(probe_directory, destinations)
                observed_interface_bindings = []
                original_socket_option = socket.socket.setsockopt

                def observe_interface_binding(
                    outbound_socket: socket.socket,
                    socket_level: int,  # ruffer: ignore[same-type-keyword-only] -- socket.setsockopt requires positional callback arguments.
                    socket_option: int,  # ruffer: ignore[same-type-keyword-only] -- socket.setsockopt requires positional callback arguments.
                    interface_name: int | bytes,
                ) -> None:
                    if (socket_level == socket.SOL_SOCKET) and (socket_option == socket.SO_BINDTODEVICE):
                        observed_interface_bindings.append((outbound_socket.type & 0xF, interface_name))

                    original_socket_option(outbound_socket, socket_level, socket_option, interface_name)

                with (
                    patch.object(socket.socket, "setsockopt", observe_interface_binding),
                    patch.object(bound_http_proxy.ProxyHandler, "report_failure") as relay_failure,
                ):
                    async with self.proxy(probe_directory, config_path):
                        (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                self.assertEqual(0, health_exit_code)
                self.assertTrue(health_report["ready"])
                relay_failure.assert_not_called()

                self.assertEqual(
                    [
                        destination_entry[0]
                        for destination_entry in destinations
                    ],
                    [
                        destination_entry["authority"]
                        for destination_entry in health_report["destinations"]
                    ],
                )

                self.assertEqual(
                    ["ready", "ready"],
                    [
                        destination_entry["status"]
                        for destination_entry in health_report["destinations"]
                    ],
                )

                self.assertEqual(1, len(dns.queries))
                self.assertGreaterEqual(len(observed_interface_bindings), 3)

                self.assertEqual(
                    {
                        (socket.SOCK_DGRAM, b"lo\0"),
                        (socket.SOCK_STREAM, b"lo\0"),
                    },
                    set(observed_interface_bindings),
                )

                self.assertEqual(["localhost"], api_peer.server_names)
                self.assertEqual(["localhost"], model_peer.server_names)
                self.assertEqual([], api_peer.requests)
                self.assertEqual([], model_peer.requests)

    async def test_silent_tls_close_keeps_verified_identity_and_leaves_time_for_the_next_probe(self) -> None:
        """A peer can complete its handshake and never acknowledge close_notify."""

        async with TlsPeer("success") as tls_peer:
            with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(3)
                release = threading.Event()

                def silent_peer() -> None:
                    (connection, _) = listener.accept()

                    with connection:
                        connection.settimeout(3)
                        with tls_peer.server_trust.wrap_socket(connection, server_side=True):
                            release.wait(3)

                probe_directory = pathlib.Path(directory)
                destination = self.destination(tls_peer, mapped=True)
                stalled = (f"localhost:{listener.getsockname()[1]}", *destination[1:])
                # The configured close allowance exceeds this entire health budget.
                config_path = self.configuration(probe_directory, [stalled, destination], health_timeout=0.2)

                async with self.proxy(probe_directory, config_path):
                    server = asyncio.create_task(asyncio.to_thread(silent_peer))

                    try:
                        (exit_code, report) = await self.health(probe_directory, config_path)
                    finally:
                        release.set()
                        await server

                self.assertEqual(0, exit_code)
                self.assertEqual(["ready", "ready"], [entry["status"] for entry in report["destinations"]])
                self.assertEqual(["localhost", "localhost"], tls_peer.server_names)
                self.assertEqual([], tls_peer.requests)

    async def test_wrong_certificate_keeps_original_hostname_and_never_sends_http(self):
        async with TlsPeer("success") as tls_peer:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)
                authority_text = f"wrong.example:{urlsplit(tls_peer.origin).port}"

                config_path = self.configuration(
                    probe_directory,
                    [(authority_text, "127.0.0.1", pathlib.Path(tls_peer.scratch.name) / "cert.pem")]
                )

                async with self.proxy(probe_directory, config_path), self.dns() as dns:
                    with expect_optional_certificate_rejection_reset():
                        (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                self.assertEqual(1, health_exit_code)
                self.assertFalse(health_report["ready"])
                self.assertEqual("failed", health_report["destinations"][0]["status"])
                self.assertEqual("SSLCertVerificationError", health_report["destinations"][0]["error_type"])
                self.assertEqual("tls", health_report["destinations"][0]["phase"])
                self.assertEqual(["wrong.example"], tls_peer.server_names)
                self.assertEqual([], tls_peer.requests)
                self.assertEqual([], dns.queries)

    async def test_mapped_connection_failure_never_queries_dns_and_next_destination_is_checked(self):
        with socket.socket() as unavailable:
            unavailable.bind(("127.0.0.1", 0))
            authority_text = f"unresolvable.invalid:{unavailable.getsockname()[1]}"

            async with TlsPeer("success") as tls_peer, self.dns() as dns:
                with tempfile.TemporaryDirectory() as temporary_directory:
                    probe_directory = pathlib.Path(temporary_directory)
                    destinations = [(authority_text, "127.0.0.1", None), self.destination(tls_peer, mapped=True)]
                    config_path = self.configuration(probe_directory, destinations)

                    async with self.proxy(probe_directory, config_path):
                        (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                    self.assertEqual(1, health_exit_code)

                    self.assertEqual(
                        ["failed", "ready"],
                        [
                            destination_entry["status"]
                            for destination_entry in health_report["destinations"]
                        ],
                    )

                    self.assertEqual("connect", health_report["destinations"][0]["phase"])
                    self.assertEqual(502, health_report["destinations"][0]["connect_status"])
                    self.assertEqual([], dns.queries)
                    self.assertEqual(["localhost"], tls_peer.server_names)
                    self.assertEqual([], tls_peer.requests)

    async def test_unlisted_authority_and_plain_http_are_denied_on_the_actual_socket(self):
        async with TlsPeer("success") as tls_peer, self.dns() as dns:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)
                config_path = self.configuration(probe_directory, [self.destination(tls_peer, mapped=True)])

                async with self.proxy(probe_directory, config_path):
                    for header in (
                        b"CONNECT unlisted.example:443 HTTP/1.1\r\n"
                        b"\r\n",
                        b"GET http://localhost/ HTTP/1.1\r\n"
                        b"Host: localhost\r\n"
                        b"\r\n",
                    ):
                        (tunnel_reader, tunnel_writer) = await asyncio.open_unix_connection(
                            probe_directory / "proxy.sock"
                        )

                        try:
                            tunnel_writer.write(header)
                            await tunnel_writer.drain()

                            connect_response = await asyncio.wait_for(
                                tunnel_reader.readuntil(END_OF_CONNECT_HEADERS),
                                1
                            )

                            self.assertIn(b"403", connect_response)
                        finally:
                            tunnel_writer.close()
                            await tunnel_writer.wait_closed()

                self.assertEqual([], dns.queries)
                self.assertEqual([], tls_peer.server_names)
                self.assertEqual([], tls_peer.requests)

    async def test_absent_public_ca_keeps_system_verification_and_refuses_untrusted_peer(self):
        async with TlsPeer("success") as tls_peer:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)
                authority_text = f"localhost:{urlsplit(tls_peer.origin).port}"
                config_path = self.configuration(probe_directory, [(authority_text, "127.0.0.1", None)])

                async with self.proxy(probe_directory, config_path):
                    with expect_optional_certificate_rejection_reset():
                        (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                self.assertEqual(1, health_exit_code)
                self.assertEqual("SSLCertVerificationError", health_report["destinations"][0]["error_type"])
                self.assertEqual("tls", health_report["destinations"][0]["phase"])
                self.assertEqual(["localhost"], tls_peer.server_names)
                self.assertEqual([], tls_peer.requests)

    async def test_connect_reply_wait_shares_the_health_aggregate_deadline(self):
        from provider_core.process_status import ProcessStatus

        connect_headers = []
        writers = []
        connection_tasks = set()

        async def stall(tunnel_reader, tunnel_writer):
            connection_tasks.add(asyncio.current_task())
            writers.append(tunnel_writer)

            try:
                connect_headers.append(await tunnel_reader.readuntil(END_OF_CONNECT_HEADERS))

                await tunnel_reader.read()
            finally:
                tunnel_writer.close()
                await tunnel_writer.wait_closed()

        with tempfile.TemporaryDirectory() as temporary_directory:
            probe_directory = pathlib.Path(temporary_directory)

            config_path = self.configuration(
                probe_directory,
                [("api.example:443", "127.0.0.1", None)],
                health_timeout=0.2
            )

            ProcessStatus(probe_directory, "proxy").refresh("ready")
            listener = await asyncio.start_unix_server(stall, probe_directory / "proxy.sock")

            try:
                check_started_at = time.monotonic()
                (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                self.assertLess(time.monotonic() - check_started_at, 1.5)
                self.assertEqual(1, health_exit_code)
                self.assertEqual("failed", health_report["destinations"][0]["status"])
                self.assertEqual("connect", health_report["destinations"][0]["phase"])
                self.assertEqual(1, len(connect_headers))
                self.assertEqual(b"CONNECT api.example:443 HTTP/1.1", connect_headers[0].split(b"\r\n", 1)[0])
                self.assertNotIn(b"Authorization:", connect_headers[0])
            finally:
                listener.close()
                await listener.wait_closed()

                for tunnel_writer in writers:
                    tunnel_writer.close()

                if connection_tasks:
                    await asyncio.wait_for(asyncio.gather(*connection_tasks), 2)

    async def test_trust_and_unix_connection_failures_name_the_actual_owned_step(self):
        from provider_core.process_status import ProcessStatus

        with tempfile.TemporaryDirectory() as temporary_directory:
            probe_directory = pathlib.Path(temporary_directory)

            ProcessStatus(probe_directory, "proxy").refresh("ready")

            for (public_ca_path, expected_phase, expected_error_type) in (
                (probe_directory / "missing-public-ca.pem", "trust", "StartupFileRejected"),
                (None, "unix_connect", "FileNotFoundError"),
            ):
                with self.subTest(phase=expected_phase):
                    config_path = self.configuration(probe_directory, [("api.example:443", None, public_ca_path)])
                    (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                    self.assertEqual(1, health_exit_code)
                    self.assertEqual("ready", health_report["liveness"]["status"])
                    destination_failure = health_report["destinations"][0]

                    self.assertEqual("failed", destination_failure["status"])
                    self.assertEqual(expected_phase, destination_failure["phase"])
                    self.assertEqual(expected_error_type, destination_failure["error_type"])
                    self.assertNotIn("connect_status", destination_failure)

    async def test_aggregate_deadline_reports_unchecked_destinations(self):
        async with TlsPeer("tls-stall") as stalled, TlsPeer("success") as later_peer:
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)

                config_path = self.configuration(
                    probe_directory,
                    [self.destination(stalled, mapped=True), self.destination(later_peer, mapped=True)],
                    health_timeout=0.2,
                )

                async with self.proxy(probe_directory, config_path):
                    check_started_at = time.monotonic()
                    (health_exit_code, health_report) = await self.health(probe_directory, config_path)
                    elapsed_seconds = time.monotonic() - check_started_at

                self.assertEqual(1, health_exit_code)
                self.assertLess(elapsed_seconds, 1.5)

                self.assertEqual(
                    ["failed", "unchecked"],
                    [
                        destination_entry["status"]
                        for destination_entry in health_report["destinations"]
                    ],
                )

                self.assertEqual("tls", health_report["destinations"][0]["phase"])
                self.assertTrue(stalled.received.is_set())
                self.assertEqual([], later_peer.server_names)
                self.assertEqual([], later_peer.requests)

    async def test_eleven_model_tunnels_leave_api_and_health_progress_with_sixteen_slots(self):
        release_api = asyncio.Event()

        async def api_response(_head, _body):
            await release_api.wait()

            return b"data"

        async with (
            api_tls_peer("success", response_factory=api_response) as api_peer,
            TlsPeer("success", handshake_seconds=5) as model_peer,
            self.dns() as dns,
        ):
            with tempfile.TemporaryDirectory() as temporary_directory:
                probe_directory = pathlib.Path(temporary_directory)

                config_path = self.configuration(
                    probe_directory,
                    [self.destination(api_peer, mapped=True), self.destination(model_peer, mapped=False)],
                    connections=16,
                )

                tunnels = []

                api_transport = HttpTransport(
                    trust=api_peer.trust,
                    exchange_seconds=3,
                    retirement_seconds=1,
                    proxy_socket=str(probe_directory / "proxy.sock"),
                )

                api_exchange = None

                async with self.proxy(probe_directory, config_path):
                    try:
                        for _ in range(11):
                            (tunnel_reader, tunnel_writer) = await asyncio.open_unix_connection(
                                probe_directory / "proxy.sock"
                            )

                            tunnels.append(tunnel_writer)

                            model_authority = f"localhost:{urlsplit(model_peer.origin).port}"

                            connect_request = (
                                f"CONNECT {model_authority} HTTP/1.1".encode("ascii") + END_OF_CONNECT_HEADERS
                            )

                            tunnel_writer.write(connect_request)

                            await tunnel_writer.drain()

                            connect_response = await asyncio.wait_for(
                                tunnel_reader.readuntil(END_OF_CONNECT_HEADERS),
                                1
                            )

                            self.assertIn(b"200", connect_response)

                        api_exchange = asyncio.create_task(
                            api_transport.exchange(
                                httpx.Request("GET", f"https://localhost:{urlsplit(api_peer.origin).port}/progress"),
                                maximum_bytes=4,
                            )
                        )

                        await asyncio.wait_for(api_peer.received.wait(), 2)
                        self.assertFalse(api_exchange.done())
                        (health_exit_code, health_report) = await self.health(probe_directory, config_path)

                        self.assertEqual(0, health_exit_code)
                        self.assertTrue(health_report["ready"])
                        self.assertFalse(api_exchange.done())
                        release_api.set()
                        api_reply = await asyncio.wait_for(api_exchange, 2)

                        self.assertEqual(b"data", api_reply.body)
                        self.assertEqual(1, len(api_peer.requests))
                        self.assertEqual(12, len(dns.queries))
                        self.assertEqual([], model_peer.requests)
                    finally:
                        release_api.set()

                        for tunnel_writer in tunnels:
                            tunnel_writer.close()
                            await tunnel_writer.wait_closed()

                        if api_exchange is not None:
                            await asyncio.gather(api_exchange, return_exceptions=True)

                        await api_transport.retire()
