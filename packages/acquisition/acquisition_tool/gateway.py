"""Expose one explicit outbound route through the acquisition Unix gateway.

Interface routing remains owned by bound_http_proxy. For an upstream proxy,
python-socks owns negotiation; the existing HTTP handler owns forwarding,
limits and diagnostics. No failed proxy connection falls back to direct access.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from provider_core import bound_http_proxy
from provider_core.container_guard import require_container
from provider_core.diagnostic_text import OperatorNote, configure_logging

if TYPE_CHECKING:
    import socket

    from python_socks.sync import Proxy

# Accepted upstream wire protocols belong to the acquisition URL boundary.
# repo-check: allow-module-constant
UPSTREAM_PROXY_SCHEMES = ("http", "socks5", "socks5h")


def upstream_proxy(proxy_url: str) -> Proxy:
    """Admit the explicit proxy URL and leave negotiation to python-socks."""
    from python_socks.sync import Proxy  # ruffer: ignore[ruff-PLC0415] -- Upstream-only dependency.

    try:
        proxy_endpoint = urlsplit(proxy_url)
        proxy_port = proxy_endpoint.port
    except ValueError as malformed_proxy:
        raise ValueError(
            OperatorNote("Cannot select acquisition proxy: its URL or port is malformed.")
        ) from malformed_proxy

    if not (
        (proxy_endpoint.scheme in UPSTREAM_PROXY_SCHEMES) and
        proxy_endpoint.hostname and
        (proxy_port) and
        (proxy_endpoint.username is None) and
        (proxy_endpoint.password is None) and
        (proxy_endpoint.path in {"", "/"}) and
        (not proxy_endpoint.query) and
        (not proxy_endpoint.fragment)
    ):
        raise ValueError(
            OperatorNote(
                f"Cannot select acquisition proxy: use scheme://host:port with scheme in "
                f"[{', '.join(UPSTREAM_PROXY_SCHEMES)}] and no credentials, path, query or fragment."
            )
        )

    # socks5h delegates destination DNS to the proxy; socks5 resolves locally.
    negotiation_url = (
        proxy_endpoint._replace(scheme="socks5", path="").geturl() if proxy_endpoint.scheme == "socks5h" else proxy_url
    )

    return Proxy.from_url(negotiation_url, rdns=(proxy_endpoint.scheme != "socks5"))


class UpstreamHandler(bound_http_proxy.ProxyHandler):
    """Keep forwarding policy in the shared handler and select one proxy peer."""

    def connect(
        self,
        host: str,  # ruffer: ignore[generic-variable] -- ProxyHandler callback keyword.
        port: int,
    ) -> socket.socket:
        """Connect through the selected proxy without a direct-route retry."""
        from python_socks import ProxyError  # ruffer: ignore[ruff-PLC0415] -- Upstream-only dependency.

        try:
            return self.server.proxy_connection.connect(host, port, timeout=self.transport_policy.connect_seconds)
        except ProxyError as proxy_failure:
            # The HTTP boundary reports connection failures as 502 and logs causes.
            raise OSError(
                OperatorNote("The selected upstream proxy refused or interrupted acquisition")
            ) from proxy_failure


class UpstreamGateway(bound_http_proxy.UnixProxyServer):
    """Expose the selected upstream transport through the private Unix socket."""

    request_handler = UpstreamHandler  # ruffer: ignore[generic-variable] -- ProxyServer handler extension point.

    def __init__(
        self,
        socket_path: Path,
        proxy_connection: Proxy,
        *,
        transport_policy: bound_http_proxy.ProxyTransportPolicy = bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
    ) -> None:
        """Own one configured proxy connection factory for accepted clients."""
        self.proxy_connection = proxy_connection

        super().__init__(socket_path, "system", transport_policy=transport_policy)


def main() -> None:
    """Start the worker gateway only inside its acquisition container."""
    require_container()

    argument_parser = argparse.ArgumentParser(description=__doc__)

    argument_parser.add_argument(
        "--route",
        required=True,
        help="system, a host interface, or an upstream HTTP/SOCKS proxy URL"
    )

    argument_parser.add_argument("--unix-socket", required=True, type=Path)
    argument_parser.add_argument("--ready-file", required=True, type=Path)
    argument_parser.add_argument("--resolver-file", required=True, type=Path)
    gateway_options = argument_parser.parse_args()

    if "://" not in gateway_options.route:
        os.execv(  # ruffer: ignore[ruff-S606] -- Same interpreter and fixed delegated CLI.
            sys.executable,
            [
                sys.executable,
                "-P",
                "-B",
                "-m",
                "provider_core.bound_http_proxy",
                "--interface",
                gateway_options.route,
                "--unix-socket",
                str(gateway_options.unix_socket),
                "--ready-file",
                str(gateway_options.ready_file),
                "--resolver-file",
                str(gateway_options.resolver_file),
            ],
        )

    configure_logging(logging.WARNING)

    try:
        proxy_connection = upstream_proxy(gateway_options.route)
    except (ValueError, OSError) as startup_failure:
        bound_http_proxy.log_failure("Acquisition proxy startup", startup_failure)
        raise SystemExit(1) from None

    with UpstreamGateway(gateway_options.unix_socket, proxy_connection) as gateway_server:
        bound_http_proxy.publish_readiness(gateway_options.ready_file, f"{gateway_server.server_address}\n")
        gateway_server.serve_forever()


if __name__ == "__main__":
    main()
