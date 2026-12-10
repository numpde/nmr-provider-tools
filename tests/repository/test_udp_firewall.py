"""The firewall qualification refuses inherited namespaces and owns its sockets."""

import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.container_guard import require_container
from operations.delivery import qualify_udp_firewall

require_container()


class UdpFirewallQualificationTests(unittest.TestCase):
    def test_inherited_namespace_is_refused_before_reading_candidate_rules(self) -> None:
        program = Path(__file__).resolve().parents[2] / "operations/delivery/qualify_udp_firewall.py"

        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(program),
                "--rules",
                "/does-not-exist",
                "--reply-port",
                "60002",
                "--allowed-port",
                "60001",
                "--denied-port",
                "60003",
                "--peer-port",
                "62000",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(2, completed.returncode)
        self.assertIn("Refusing the host network namespace", completed.stderr)
        self.assertNotIn("No such file", completed.stderr)

    def test_fixture_observes_unfiltered_return_and_new_datagrams_and_releases_ports(self) -> None:
        observed = qualify_udp_firewall.returned_datagram(62000, 60002)

        self.assertTrue(observed["request_received"])
        self.assertTrue(observed["reply_received"])
        self.assertTrue(qualify_udp_firewall.new_datagram(62001, 60003))

        for port in (62000, 60002, 62001, 60003):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
                channel.bind(("127.0.0.1", port))

    def test_drop_and_reject_are_both_failed_receives_without_hiding_other_errors(self) -> None:
        for error in (TimeoutError(), ConnectionRefusedError()):
            with (
                self.subTest(error_type=type(error).__name__),
                patch.object(socket.socket, "recvfrom", side_effect=error),
            ):
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
                    self.assertFalse(qualify_udp_firewall.receive(channel, b"fixture"))

        with (
            patch.object(socket.socket, "recvfrom", side_effect=PermissionError()),
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel,
            self.assertRaises(PermissionError),
        ):
            qualify_udp_firewall.receive(channel, b"fixture")
