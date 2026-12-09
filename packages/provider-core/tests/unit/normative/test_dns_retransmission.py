"""A lost DNS datagram can recover without selecting another route."""

import socket
import struct
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from provider_core.container_guard import require_container

require_container()

from provider_core import bound_http_proxy  # ruffer: ignore[ruff-E402] -- Container admission.


class DNSRetransmissionTests(unittest.TestCase):
    """Keep packet-loss recovery inside the selected DNS exchange."""

    def test_dropped_first_query_reuses_the_socket_and_transaction(self) -> None:
        """A retransmitted lookup keeps its client socket and wire question."""

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as dns_server:
            dns_server.bind(("127.0.0.1", 0))
            dns_server.settimeout(4)

            def answer_second_query() -> tuple[bytes, bytes, tuple[str, int], tuple[str, int]]:
                (first_query, first_peer) = dns_server.recvfrom(65535)
                (second_query, second_peer) = dns_server.recvfrom(65535)

                dns_response = (
                    second_query[:2]
                    + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0)
                    + second_query[12:]
                    + b"\xc0\x0c"
                    + struct.pack("!HHIH", 1, 1, 60, 4)
                    + socket.inet_aton("203.0.113.1")
                )

                dns_server.sendto(dns_response, second_peer)

                return (first_query, second_query, first_peer, second_peer)

            with (
                ThreadPoolExecutor(max_workers=1) as dns_executor,
                patch.object(bound_http_proxy.dns_adapter, "PORT", dns_server.getsockname()[1]),
            ):
                served_queries = dns_executor.submit(answer_second_query)

                resolved_addresses = bound_http_proxy.resolve_ipv4_bound(
                    "example.invalid",
                    "system",
                    deadline=bound_http_proxy.time.monotonic() + 3,
                    dns_servers=("127.0.0.1",),
                )

                (first_query, second_query, first_peer, second_peer) = served_queries.result(timeout=4)

            self.assertEqual(("203.0.113.1",), resolved_addresses)
            self.assertEqual(first_query, second_query)
            self.assertEqual(first_peer, second_peer)
