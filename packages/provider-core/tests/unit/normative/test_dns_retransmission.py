"""A lost DNS datagram can recover without selecting another route."""

import socket
import struct
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from provider_core.container_guard import require_container

require_container()

from provider_core import bound_http_proxy  # ruffer: ignore[ruff-E402] -- Container admission.


class DNSRetransmissionTests(unittest.TestCase):
    """Keep packet-loss recovery inside the selected DNS exchange."""

    def test_dropped_first_query_recovers_from_a_fresh_source_port(self) -> None:
        """A retry preserves its wire question and changes the local source port."""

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
            self.assertEqual(first_peer[0], second_peer[0])

            self.assertNotEqual(
                first_peer[1],
                second_peer[1],
                f"{first_peer=} and {second_peer=} should use different local ports"
            )

    def test_two_unanswered_attempts_share_the_parent_budget(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as dns_server:
            dns_server.bind(("127.0.0.1", 0))
            dns_server.settimeout(2)

            def collect_queries() -> list[tuple[bytes, tuple[str, int]]]:
                return [dns_server.recvfrom(65535), dns_server.recvfrom(65535)]

            with (
                ThreadPoolExecutor(max_workers=1) as executor,
                patch.object(bound_http_proxy.dns_adapter, "PORT", dns_server.getsockname()[1]),
            ):
                captured = executor.submit(collect_queries)
                started = time.monotonic()

                with self.assertRaises(bound_http_proxy.ProxyResolutionFailed):
                    bound_http_proxy.resolve_ipv4_bound(
                        "example.invalid",
                        "system",
                        deadline=started + 0.4,
                        dns_servers=("127.0.0.1",)
                    )

                elapsed = time.monotonic() - started
                queries = captured.result(timeout=2)

            self.assertLess(
                elapsed,
                1,
                f"{elapsed=} should stay inside the original short parent budget with scheduling allowance"
            )

            self.assertEqual(queries[0][0], queries[1][0])
            self.assertNotEqual(queries[0][1][1], queries[1][1][1])

    def test_late_first_reply_can_still_complete_after_the_fresh_port_retry(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as dns_server:
            dns_server.bind(("127.0.0.1", 0))
            dns_server.settimeout(4)

            def answer_original_port() -> tuple[str, int]:
                (first_query, first_peer) = dns_server.recvfrom(65535)

                dns_server.recvfrom(65535)

                response = (
                    first_query[:2]
                    + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0)
                    + first_query[12:]
                    + b"\xc0\x0c"
                    + struct.pack("!HHIH", 1, 1, 60, 4)
                    + socket.inet_aton("203.0.113.1")
                )

                dns_server.sendto(response, first_peer)

                return first_peer

            with (
                ThreadPoolExecutor(max_workers=1) as executor,
                patch.object(bound_http_proxy.dns_adapter, "PORT", dns_server.getsockname()[1]),
            ):
                original = executor.submit(answer_original_port)

                addresses = bound_http_proxy.resolve_ipv4_bound(
                    "example.invalid",
                    "system",
                    deadline=time.monotonic() + 3,
                    dns_servers=("127.0.0.1",)
                )

                original.result(timeout=4)

            self.assertEqual(("203.0.113.1",), addresses)
