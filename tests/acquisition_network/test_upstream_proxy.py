"""Exercise acquisition requests through a real upstream SOCKS connection."""

from __future__ import annotations

import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from acquisition_tool import gateway
from acquisition_tool.gateway import UpstreamGateway, upstream_proxy

if TYPE_CHECKING:
    from collections.abc import Iterator

    from python_socks.sync import Proxy


class SocksOrigin(socketserver.StreamRequestHandler):
    """Record the selected destination and return controlled SOCKS outcomes."""

    def handle(self) -> None:
        """Complete the fixture's SOCKS5 handshake and one HTTP response."""
        self.request.settimeout(3)
        self.rfile.read(2)
        self.rfile.read(1)
        self.wfile.write(b"\x05\x00")
        header = self.rfile.read(4)

        if header[3] == 3:  # ruffer: ignore[ruff-PLR2004] -- SOCKS5 domain-name address type.
            destination_host = self.rfile.read(self.rfile.read(1)[0]).decode()
        else:
            destination_host = socket.inet_ntoa(self.rfile.read(4))

        port = int.from_bytes(self.rfile.read(2), "big")

        self.server.destinations.append((destination_host, port))
        self.wfile.write(bytes([5, self.server.reply, 0, 1]) + b"\x7f\x00\x00\x01\x00\x50")

        if not self.server.reply:
            self.server.request = self.rfile.readline()

            self.wfile.write(b"HTTP/1.1 200 OK\r\n"
                b"Content-Length: 18\r\n"
                b"Connection: close\r\n"
                b"\r\n"
                b"from-chosen-proxy!")


@contextmanager
def serving(fixture_server: socketserver.BaseServer) -> Iterator[socketserver.BaseServer]:
    """Join the fixture listener before closing its socket."""
    serving_thread = threading.Thread(target=fixture_server.serve_forever)

    serving_thread.start()

    try:
        yield fixture_server
    finally:
        fixture_server.shutdown()
        serving_thread.join()
        fixture_server.server_close()


class AcquisitionProxyTests(unittest.TestCase):
    """Exercise gateway startup and forwarding through the selected route."""

    bundle_root = Path(gateway.__file__).resolve().parents[1]

    def test_upstream_connection_uses_the_selected_transport_allowance(self) -> None:
        transport_policy = replace(gateway.bound_http_proxy.DEFAULT_TRANSPORT_POLICY, connect_seconds=12.75)

        with serving(socketserver.ThreadingTCPServer(("127.0.0.1", 0), SocksOrigin)) as socks_origin:
            (socks_origin.destinations, socks_origin.reply) = ([], 0)
            connection_factory = upstream_proxy(f"socks5h://127.0.0.1:{socks_origin.server_address[1]}")

            with patch.object(connection_factory, "connect", wraps=connection_factory.connect) as connect:
                response = self.request(
                    connection_factory,
                    "selected.invalid",
                    tunnel=True,
                    transport_policy=transport_policy,
                )

            self.assertIn(b"from-chosen-proxy!", response)
            connect.assert_called_once_with("selected.invalid", 443, timeout=12.75)

    def gateway_command(self, *, route_selection: str, fixture_directory: Path) -> list[str]:
        """Use only the extracted bundle when starting its actual worker CLI."""

        return [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            "import sys; sys.path.insert(0,sys.argv.pop(1)); from acquisition_tool.gateway import main; main()",
            str(self.bundle_root),
            "--route",
            route_selection,
            "--unix-socket",
            str(fixture_directory / "gateway.sock"),
            "--ready-file",
            str(fixture_directory / "gateway.ready"),
            "--resolver-file",
            str(fixture_directory / "resolvers"),
        ]

    def test_supported_gateway_routes_start_from_the_extracted_bundle(self) -> None:
        """Imports and helper tests cannot establish that CLI composition starts."""

        route_selections = (
            "system",
            "lo",
            *(
                f"{proxy_scheme}://127.0.0.1:1"
                for proxy_scheme in gateway.UPSTREAM_PROXY_SCHEMES
            ),
        )

        for route_selection in route_selections:
            with self.subTest(route_selection=route_selection), tempfile.TemporaryDirectory() as scratch_directory:
                fixture_directory = Path(scratch_directory)

                (fixture_directory / "resolvers").write_text("nameserver 192.0.2.53\n")

                with subprocess.Popen(  # ruffer: ignore[ruff-S603] -- Fixed CLI and controlled loopback routes.
                    self.gateway_command(route_selection=route_selection, fixture_directory=fixture_directory),
                    env={"PROVIDER_CORE_IN_CONTAINER": "1", "PYTHONPATH": str(self.bundle_root)},
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                ) as gateway_process:
                    try:
                        readiness_deadline = time.monotonic() + 5

                        while not (fixture_directory / "gateway.ready").exists():
                            if gateway_process.poll() is not None:
                                (_, startup_error) = gateway_process.communicate(timeout=3)

                                self.fail(startup_error.decode("utf-8", errors="replace"))

                            self.assertLess(time.monotonic(), readiness_deadline, "Gateway readiness did not arrive")
                            time.sleep(0.01)

                        self.assertIsNone(gateway_process.poll())
                        self.assertTrue((fixture_directory / "gateway.sock").is_socket())

                        self.assertEqual(
                            str(fixture_directory / "gateway.sock") + "\n",
                            (fixture_directory / "gateway.ready").read_text(),
                        )

                        self.assertEqual(0o600, (fixture_directory / "gateway.ready").stat().st_mode & 0o777)
                    finally:
                        if gateway_process.poll() is None:
                            gateway_process.terminate()

                        try:
                            (gateway_stdout, gateway_stderr) = gateway_process.communicate(timeout=5)
                        except subprocess.TimeoutExpired:
                            gateway_process.kill()
                            gateway_process.communicate(timeout=5)
                            raise

                    self.assertEqual(b"", gateway_stdout)
                    self.assertNotIn(b"Traceback", gateway_stderr)

    def test_rejected_proxy_routes_do_not_publish_or_disclose_input(self) -> None:
        """Startup diagnostics retain the rejection while withholding private URL bytes."""
        private_value = "PRIVATE_PROXY_CANARY"

        route_selections = (
            f"socks5h://user:{private_value}@127.0.0.1:1",
            f"socks5h://127.0.0.1:{private_value}",
        )

        for route_selection in route_selections:
            with self.subTest(route_selection=route_selection), tempfile.TemporaryDirectory() as scratch_directory:
                fixture_directory = Path(scratch_directory)

                refused_startup = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed CLI and private input canaries.
                    self.gateway_command(route_selection=route_selection, fixture_directory=fixture_directory),
                    env={"PROVIDER_CORE_IN_CONTAINER": "1", "PYTHONPATH": str(self.bundle_root)},
                    capture_output=True,
                    timeout=5,
                    check=False,
                )

                self.assertEqual(1, refused_startup.returncode)
                self.assertFalse((fixture_directory / "gateway.ready").exists())
                self.assertFalse((fixture_directory / "gateway.sock").exists())
                refusal_output = refused_startup.stdout + refused_startup.stderr

                self.assertIn(b"Acquisition proxy startup", refusal_output)
                self.assertNotIn(private_value.encode(), refusal_output)
                self.assertNotIn(b"Traceback", refusal_output)

    def request(
        self,
        proxy_connection: Proxy,
        destination_host: str,
        *,
        tunnel: bool = False,
        transport_policy=gateway.bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
    ) -> bytes:
        """Read one HTTP result from the real upstream gateway."""

        with tempfile.TemporaryDirectory() as fixture_directory:
            gateway_socket_path = Path(fixture_directory) / "gateway.sock"

            with (
                serving(UpstreamGateway(gateway_socket_path, proxy_connection, transport_policy=transport_policy)),
                socket.socket(socket.AF_UNIX) as gateway_client,
            ):
                gateway_client.settimeout(3)
                gateway_client.connect(str(gateway_socket_path))

                if tunnel:
                    gateway_client.sendall(
                        f"CONNECT {destination_host}:443 HTTP/1.1\r\n"
                        f"Host: {destination_host}:443\r\n"
                        f"\r\n".encode()
                    )

                    self.assertEqual(b"200", gateway_client.recv(4096).split()[1])

                request_target = "/artifact" if tunnel else f"http://{destination_host}/artifact"

                gateway_client.sendall(
                    f"GET {request_target} HTTP/1.1\r\n"
                    f"Host: {destination_host}\r\n"
                    f"Connection: close\r\n"
                    f"\r\n".encode()
                )

                response_chunks = []

                while response_chunk := gateway_client.recv(4096):
                    response_chunks.append(response_chunk)

                return b"".join(response_chunks)

    def test_request_uses_selected_socks_proxy_and_remote_dns(self) -> None:
        """An unresolved local name reaches the SOCKS proxy unchanged."""

        with serving(socketserver.ThreadingTCPServer(("127.0.0.1", 0), SocksOrigin)) as socks_origin:
            (socks_origin.destinations, socks_origin.reply) = ([], 0)

            proxy_response = self.request(
                upstream_proxy(f"socks5h://127.0.0.1:{socks_origin.server_address[1]}"),
                "only-upstream.invalid",
                tunnel=True,
            )

            self.assertIn(b"from-chosen-proxy!", proxy_response)
            self.assertEqual([("only-upstream.invalid", 443)], socks_origin.destinations)
            self.assertEqual(b"GET /artifact HTTP/1.1\r\n", socks_origin.request)

    def test_upstream_refusal_does_not_fall_back_to_reachable_origin(self) -> None:
        """A proxy refusal never opens the otherwise reachable destination."""

        with socket.socket() as reachable_origin:
            reachable_origin.bind(("127.0.0.1", 0))
            reachable_origin.listen()
            reachable_origin.settimeout(0.1)

            with serving(socketserver.ThreadingTCPServer(("127.0.0.1", 0), SocksOrigin)) as socks_origin:
                (socks_origin.destinations, socks_origin.reply) = ([], 5)

                with self.assertLogs("provider_core.proxy", level="ERROR") as failure_logs:
                    proxy_response = self.request(
                        upstream_proxy(f"socks5h://127.0.0.1:{socks_origin.server_address[1]}"),
                        f"127.0.0.1:{reachable_origin.getsockname()[1]}",
                    )

                self.assertIn(b"502", proxy_response)
                self.assertIn("ProxyError", " ".join(failure_logs.output))

                with self.assertRaises(TimeoutError):
                    reachable_origin.accept()
