"""Service proxy admits explicit routes without changing destination TLS identity."""

from provider_core.container_guard import require_container

require_container()

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import pathlib
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

from provider_core import bound_http_proxy, provider_proxy
from provider_core.provider_proxy import ServicePolicy, ServiceProxyHandler, ServiceProxyServer


class ServiceProxyTests(unittest.TestCase):
    def test_private_shared_and_live_admission_reserve_and_release_exactly_once(self):
        for (live_configuration, shared_socket) in ((None, False), (None, True), (object(), False)):
            with self.subTest(live_configuration=(live_configuration is not None), shared_socket=shared_socket):
                server = ServiceProxyServer.__new__(ServiceProxyServer)
                server._slots = bound_http_proxy.ConnectionAdmission(1)
                server.live_configuration = live_configuration
                server.shared_socket = shared_socket
                server.settings_snapshot = None
                server.transport_policy = bound_http_proxy.DEFAULT_TRANSPORT_POLICY
                server.max_admission_delay_seconds = 1
                server.admission_order = "ready"
                server.pending = []
                server._request_settings_lock = threading.Lock()
                server._request_settings = {}
                server.shutdown_request = Mock()
                request = object()

                def finish_worker(_request, _address, *, admission=server._slots):
                    self.assertEqual((1, 1), admission.load())
                    admission.release()

                server.start_reserved_request = Mock(side_effect=finish_worker)

                server.process_request(request, "client")

                server.start_reserved_request.assert_called_once_with(request, "client")
                self.assertEqual((0, 1), server._slots.load())

                # A busy listener rejects without starting another worker.
                self.assertTrue(server._slots.acquire())

                server.pending.append((0, 10, object(), "queued", None))
                server._start_waiting = Mock()
                rejected = object()

                server.process_request(rejected, "client")

                server.start_reserved_request.assert_called_once_with(request, "client")
                server.shutdown_request.assert_called_once_with(rejected)
                self.assertEqual((1, 1), server._slots.load())

    def test_request_keeps_route_and_transport_from_one_settings_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "proxy.toml"

            def write(destination, address, header_seconds):
                settings_path.write_text(
                    '[proxy]\n'
                    'interface = "system"\n'
                    'max_connections = 2\n'
                    'header_seconds = ' + str(header_seconds) + f'\n'
                    f'connect_seconds = 6\n'
                    f'health_timeout_seconds = 5\n'
                    f'relay_idle_seconds = 7\n'
                    f'dns_query_seconds = 2\n'
                    f'admission_reply_seconds = 1\n'
                    f'log_level = "INFO"\n'
                    f'[proxy.destinations."{destination}:443"]\n'
                    f'connect_address = "{address}"\n'
                )

            live = provider_proxy.LiveProxyConfiguration(settings_path)

            write("api.example", "192.0.2.1", 8)
            first = live.read()

            write("other.example", "192.0.2.2", 8)
            following = live.read()

            server = SimpleNamespace(
                settings_snapshot=first,
                policy=first.policy,
                transport_policy=first.transport_policy,
                outbound_interface="system",
                dns_servers=None,
            )

            handler = ServiceProxyHandler.__new__(ServiceProxyHandler)
            handler.request = Mock()
            handler.server = server
            outbound = MagicMock()
            outbound.__enter__.return_value = outbound

            def reload_during_header(_client, *, transport_policy):
                server.settings_snapshot = following
                server.policy = following.policy
                server.transport_policy = following.transport_policy

                return (
                    b"CONNECT api.example:443 HTTP/1.1\r\n"
                    b"\r\n",
                    b""
                )

            with (
                patch.object(bound_http_proxy, "receive_headers", side_effect=reload_during_header),
                patch.object(bound_http_proxy, "connect_bound", return_value=outbound) as connect,
                patch.object(bound_http_proxy, "relay"),
            ):
                handler.handle()

            connect.assert_called_once_with(
                "192.0.2.1",
                443,
                "system",
                transport_policy=first.transport_policy,
            )

            self.assertIn(call.settimeout(7), handler.request.mock_calls)

    def test_queued_request_keeps_acceptance_snapshot_and_failed_start_retires_it(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "proxy.toml"

            def write(destination, address, header_seconds):
                settings_path.write_text(
                    f'[proxy]\n'
                    f'interface = "system"\n'
                    f'max_connections = 1\n'
                    f'max_admission_delay_seconds = 1\n'
                    f'header_seconds = {header_seconds}\n'
                    f'connect_seconds = 6\n'
                    f'health_timeout_seconds = 5\n'
                    f'relay_idle_seconds = 7\n'
                    f'dns_query_seconds = 2\n'
                    f'admission_reply_seconds = 1\n'
                    f'log_level = "INFO"\n'
                    f'[proxy.destinations."{destination}:443"]\n'
                    f'connect_address = "{address}"\n'
                )

            configuration = provider_proxy.LiveProxyConfiguration(settings_path)

            write("first.example", "192.0.2.1", 5)
            first = configuration.read()

            write("second.example", "192.0.2.2", 8)
            following = configuration.read()
            server = ServiceProxyServer.__new__(ServiceProxyServer)
            server.settings_snapshot = first
            server.policy = first.policy
            server.transport_policy = first.transport_policy
            server.live_configuration = configuration
            server.shared_socket = True
            server.max_admission_delay_seconds = 1
            server.admission_order = "ready"
            server.pending = deque()
            server._request_settings_lock = threading.Lock()
            server._request_settings = {}
            server._slots = bound_http_proxy.ConnectionAdmission(1)
            server.shutdown_request = Mock()

            self.assertTrue(server._slots.acquire())
            (request, peer) = socket.socketpair()

            try:
                with patch("provider_core.provider_proxy.time.monotonic", return_value=100):
                    server.process_request(request, "client")

                self.assertEqual((101, 106), tuple(server.pending[0][:2]))
                server.settings_snapshot = following
                server.policy = following.policy
                server.transport_policy = following.transport_policy

                server._slots.release()

                with (
                    patch("provider_core.provider_proxy.time.monotonic", return_value=101),
                    patch.object(server, "start_reserved_request") as start,
                ):
                    server._start_waiting()

                self.assertEqual(server.request_settings_snapshot(request), first)
                start.assert_called_once_with(request, "client")
                server._request_settings.pop(request)

                (failed_request, failed_peer) = socket.socketpair()
                server.max_admission_delay_seconds = 0
                server.shutdown_request = Mock()

                with (
                    patch.object(server, "start_reserved_request", side_effect=RuntimeError("start failed")),
                    patch.object(server, "handle_error"),
                ):
                    server.process_request(failed_request, "client")

                self.assertEqual(server._request_settings, {})
                failed_peer.close()
            finally:
                peer.close()

                if request.fileno() >= 0:
                    request.close()

    def test_transport_timeouts_are_one_reloadable_snapshot_and_bound_admission_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "proxy.toml"

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 3\n'
                'max_admission_delay_seconds = 4\n'
                'header_seconds = 5\n'
                'connect_seconds = 6\n'
                'health_timeout_seconds = 5\n'
                'health_interval_seconds = 30\n'
                'relay_idle_seconds = 7\n'
                'dns_query_seconds = 2\n'
                'log_level = "INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            live = provider_proxy.LiveProxyConfiguration(settings_path)
            initial = live.read()
            slots = bound_http_proxy.ConnectionAdmission(1)

            server = SimpleNamespace(
                policy=initial.policy,
                outbound_interface=initial.interface,
                _slots=slots,
                set_maximum_connections=slots.set_limit,
            )

            live.apply(server, initial)

            self.assertEqual((0, 3), slots.load())
            self.assertEqual(5, server.transport_policy.header_seconds)
            self.assertEqual(6, server.transport_policy.connect_seconds)
            self.assertEqual(7, server.transport_policy.relay_idle_seconds)
            self.assertEqual(2, server.transport_policy.dns_query_seconds)

            # A later admitted settings document changes future connections as
            # one unit; it does not mutate the snapshot already captured above.
            old_snapshot = server.transport_policy

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 2\n'
                'max_admission_delay_seconds = 1\n'
                'header_seconds = 8\n'
                'connect_seconds = 9\n'
                'health_timeout_seconds = 9\n'
                'health_interval_seconds = 30\n'
                'relay_idle_seconds = 10\n'
                'dns_query_seconds = 3\n'
                'log_level = "INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            replacement = live.read()

            live.apply(server, replacement)

            self.assertEqual((0, 2), slots.load())

            self.assertEqual(
                (5, 6, 7, 2),
                (
                    old_snapshot.header_seconds,
                    old_snapshot.connect_seconds,
                    old_snapshot.relay_idle_seconds,
                    old_snapshot.dns_query_seconds,
                ),
            )

            self.assertEqual(
                (8, 9, 10, 3),
                (
                    server.transport_policy.header_seconds,
                    server.transport_policy.connect_seconds,
                    server.transport_policy.relay_idle_seconds,
                    server.transport_policy.dns_query_seconds,
                ),
            )

            handler = ServiceProxyHandler.__new__(ServiceProxyHandler)
            handler.server = server

            with patch.object(bound_http_proxy, "connect_bound") as connect:
                handler.connect("api.example", 443)

            connect.assert_called_once_with(
                "api.example",
                443,
                "system",
                transport_policy=server.transport_policy,
            )

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 2\n'
                'max_admission_delay_seconds = 6\n'
                'header_seconds = 5\n'
                'connect_seconds = 9\n'
                'health_timeout_seconds = 9\n'
                'health_interval_seconds = 30\n'
                'relay_idle_seconds = 10\n'
                'dns_query_seconds = 3\n'
                'log_level = "INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            with self.assertRaises(provider_proxy.ServiceRefused):
                live.read()

            with (
                patch.object(ServiceProxyServer, "server_bind") as bind,
                self.assertRaises(provider_proxy.ServiceRefused),
            ):
                ServiceProxyServer(
                    pathlib.Path(directory) / "proxy.sock",
                    "system",
                    replacement.policy,
                    status_directory=pathlib.Path(directory),
                    live_configuration=live,
                )

            bind.assert_not_called()

    def test_live_settings_apply_atomic_replacement_and_keep_last_good_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "settings.toml"
            replacement = pathlib.Path(directory) / "replacement.toml"

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 2\n'
                'log_level = "INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
                'connect_address = "192.0.2.1"\n'
            )

            live = provider_proxy.LiveProxyConfiguration(settings_path)
            initial = live.read()

            self.assertEqual(initial.max_admission_delay_seconds, 7)
            self.assertEqual(initial.admission_order, "ready")
            self.assertEqual(10, initial.health_timeout_seconds)
            self.assertEqual(30, initial.health_interval_seconds)

            server = SimpleNamespace(
                policy=initial.policy,
                outbound_interface=initial.interface,
                _slots=(slots := bound_http_proxy.ConnectionAdmission(2)),
                set_maximum_connections=slots.set_limit,
            )

            self.assertTrue(server._slots.acquire())
            self.assertTrue(server._slots.acquire())

            replacement.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 1\n'
                'max_admission_delay_seconds = 3\n'
                'admission_order = "fifo"\n'
                'log_level = "DEBUG"\n'
                '[proxy.destinations."other.example:443"]\n'
                'connect_address = "192.0.2.2"\n'
            )

            replacement.replace(settings_path)

            with patch.object(provider_proxy.logging, "getLogger") as logger:
                live.refresh(server)
                self.assertEqual(server.max_admission_delay_seconds, 3)
                self.assertEqual(server.admission_order, "fifo")
                self.assertEqual(server.policy.authorities, frozenset({("other.example", 443)}))
                self.assertFalse(server._slots.acquire())
                server._slots.release()
                self.assertFalse(server._slots.acquire())
                logger.return_value.setLevel.assert_called_once_with("DEBUG")
                settings_path.write_text("[proxy\n")
                live.next_poll = 0

                live.refresh(server)
                self.assertEqual(server.policy.authorities, frozenset({("other.example", 443)}))
                self.assertFalse(server._slots.acquire())
                logger.return_value.warning.assert_called_once()
                logger.return_value.warning.reset_mock()

                settings_path.write_text(
                    '[proxy]\n'
                    'interface = "system"\n'
                    'max_connections = 0\n'
                    'log_level = "INFO"\n'
                    '[proxy.destinations."api.example:443"]\n'
                )

                live.next_poll = 0

                live.refresh(server)
                self.assertIn("max_connections", str(logger.return_value.warning.call_args.args[1]))

                settings_path.write_text(
                    '[proxy]\n'
                    'interface = "system"\n'
                    'max_connections = 2\n'
                    'max_admission_delay_seconds = ' + '9' * 400 + ('\n'
                        'log_level = "INFO"\n'
                        '[proxy.destinations]\n')
                )

                live.next_poll = 0

                live.refresh(server)
                self.assertEqual(server.max_admission_delay_seconds, 3)
                self.assertIn("max_admission_delay_seconds", str(logger.return_value.warning.call_args.args[1]))

                settings_path.write_text(
                    ('[proxy]\n'
                        'interface = "system"\n'
                        'max_connections = ') + '[' * 2000 + '1' + ']' * 2000,
                )

                live.next_poll = 0

                live.refresh(server)
                self.assertIn("deeply nested", str(logger.return_value.warning.call_args.args[1]))
                self.assertEqual(server.policy.authorities, frozenset({("other.example", 443)}))

            server._slots.release()
            self.assertTrue(server._slots.acquire())
            server._slots.release()

            with self.assertRaises(ValueError):
                live.read()

    def test_one_live_socket_selects_mapped_or_dns_route_by_exact_authority(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_path = pathlib.Path(temporary_directory) / "proxy.toml"

            config_path.write_text(
                '[proxy]\n'
                'interface="system"\n'
                'max_connections=8\n'
                'log_level="INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
                'connect_address="192.0.2.1"\n'
                'ca_file="/public/api-ca.pem"\n'
                '[proxy.destinations."model.example:443"]\n'
                '[proxy.destinations."api.example:8443"]\n'
                'connect_address="192.0.2.2"\n'
                '[proxy.destinations."123:9443"]\n'
                'connect_address="192.0.2.3"\n'
            )

            admitted_settings = provider_proxy.LiveProxyConfiguration(config_path).read()

            self.assertEqual(
                [("api.example", 443), ("model.example", 443), ("api.example", 8443), ("123", 9443)],
                [
                    destination_entry.authority
                    for destination_entry in admitted_settings.policy.destinations
                ],
            )

            self.assertEqual(pathlib.Path("/public/api-ca.pem"), admitted_settings.policy.destinations[0].ca_file)
            self.assertIsNone(admitted_settings.policy.destinations[1].connect_address)

            with patch.object(bound_http_proxy, "connect_bound") as connect_destination:
                admitted_settings.policy.connect("api.example", 443, "system")
                admitted_settings.policy.connect("model.example", 443, "system")
                admitted_settings.policy.connect("api.example", 8443, "system")
                admitted_settings.policy.connect("123", 9443, "system")

            self.assertEqual(
                [
                    ("192.0.2.1", 443, "system"),
                    ("model.example", 443, "system"),
                    ("192.0.2.2", 8443, "system"),
                    ("192.0.2.3", 9443, "system"),
                ],
                [
                    destination_entry.args
                    for destination_entry in connect_destination.call_args_list
                ],
            )

    def test_authority_grammar_preserves_explicit_port_bounds_and_host_spelling(self):
        for (authority_text, expected_parts) in (
            ("api.example:1", ("api.example", 1)),
            ("api.example:65535", ("api.example", 65535)),
            ("192.0.2.1:443", ("192.0.2.1", 443)),
            ("123:9443", ("123", 9443)),
        ):
            with self.subTest(authority=authority_text):
                self.assertEqual(expected_parts, provider_proxy.authority_parts(authority_text))

    def test_admission_ramp_waits_without_reserving_a_worker_and_bounds_queue(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])

        with tempfile.TemporaryDirectory() as directory:
            with ServiceProxyServer(
                pathlib.Path(directory) / "proxy.sock",
                "lo",
                policy,
                status_directory=pathlib.Path(directory),
                shared_socket=True,
            ) as server:
                server._slots.set_limit(4)
                server.max_admission_delay_seconds = 7

                for _ in range(3):
                    self.assertTrue(server._slots.acquire())

                clients = []

                with patch("provider_core.provider_proxy.time.monotonic", return_value=100):
                    for _ in range(5):
                        (owned, peer) = socket.socketpair()

                        clients.append(peer)
                        server.process_request(owned, "")

                self.assertEqual(len(server.pending), 4)
                self.assertEqual(server.pending[0][0], 103.5)
                self.assertEqual(server._slots.load(), (3, 4))
                self.assertEqual(clients[-1].recv(1), b"")
                server.server_close()

                for client in clients:
                    self.assertEqual(client.recv(1), b"")
                    client.close()

                for _ in range(3):
                    server._slots.release()

    def test_abandoned_and_expired_waiters_release_queue_capacity(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])

        with tempfile.TemporaryDirectory() as directory:
            with ServiceProxyServer(
                pathlib.Path(directory) / "proxy.sock",
                "lo",
                policy,
                status_directory=pathlib.Path(directory),
                shared_socket=True,
            ) as server:
                server._slots.set_limit(1)
                server.max_admission_delay_seconds = 7

                self.assertTrue(server._slots.acquire())
                (first, first_peer) = socket.socketpair()

                with patch("provider_core.provider_proxy.time.monotonic", return_value=100):
                    server.process_request(first, "")
                    first_peer.close()
                    server._start_waiting()
                    self.assertFalse(server.pending)
                    (second, second_peer) = socket.socketpair()

                    server.process_request(second, "")

                with patch("provider_core.provider_proxy.time.monotonic", return_value=138):
                    server._start_waiting()

                self.assertFalse(server.pending)
                self.assertEqual(second_peer.recv(1), b"")
                second_peer.close()
                server._slots.release()

    def test_later_eligible_request_does_not_wait_for_an_earlier_delay(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])

        with tempfile.TemporaryDirectory() as directory:
            with ServiceProxyServer(
                pathlib.Path(directory) / "proxy.sock",
                "lo",
                policy,
                status_directory=pathlib.Path(directory),
                shared_socket=True,
            ) as server:
                server._slots.set_limit(4)
                server.max_admission_delay_seconds = 7

                for _ in range(4):
                    self.assertTrue(server._slots.acquire())

                (first, first_peer) = socket.socketpair()
                (second, second_peer) = socket.socketpair()

                with (
                    patch("provider_core.provider_proxy.time.monotonic", return_value=100),
                    patch.object(server, "start_reserved_request") as start,
                ):
                    server.process_request(first, "")

                    for _ in range(3):
                        server._slots.release()

                    server.process_request(second, "")
                    start.assert_called_once_with(second, "")
                    self.assertEqual(len(server.pending), 1)

                second.close()
                second_peer.close()
                first_peer.close()
                server._slots.release()
                server._slots.release()

    def test_fifo_waits_for_the_earliest_connection_even_when_a_later_one_is_ready(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])

        with tempfile.TemporaryDirectory() as directory:
            with ServiceProxyServer(
                pathlib.Path(directory) / "proxy.sock",
                "lo",
                policy,
                status_directory=pathlib.Path(directory),
                shared_socket=True,
            ) as server:
                server._slots.set_limit(4)
                server.max_admission_delay_seconds = 7
                server.admission_order = "fifo"

                for _ in range(4):
                    self.assertTrue(server._slots.acquire())

                (first, first_peer) = socket.socketpair()
                (second, second_peer) = socket.socketpair()

                with (
                    patch("provider_core.provider_proxy.time.monotonic", return_value=100),
                    patch.object(server, "start_reserved_request") as start,
                ):
                    server.process_request(first, "")

                    for _ in range(3):
                        server._slots.release()

                    server.process_request(second, "")
                    start.assert_not_called()
                    self.assertEqual(len(server.pending), 2)

                with (
                    patch("provider_core.provider_proxy.time.monotonic", return_value=107),
                    patch.object(server, "start_reserved_request") as start,
                ):
                    server._start_waiting()
                    self.assertEqual([call.args[0] for call in start.call_args_list], [first, second])

                first.close()
                second.close()
                first_peer.close()
                second_peer.close()

                for _ in range(3):
                    server._slots.release()

    def test_ready_request_uses_free_slot_even_if_waiting_queue_is_full(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])

        with tempfile.TemporaryDirectory() as directory:
            with ServiceProxyServer(
                pathlib.Path(directory) / "proxy.sock",
                "lo",
                policy,
                status_directory=pathlib.Path(directory),
                shared_socket=True,
            ) as server:
                server._slots.set_limit(4)
                server.max_admission_delay_seconds = 7

                for _ in range(4):
                    self.assertTrue(server._slots.acquire())

                clients = []

                with (
                    patch("provider_core.provider_proxy.time.monotonic", return_value=100),
                    patch.object(server, "start_reserved_request") as start,
                ):
                    for _ in range(4):
                        (owned, peer) = socket.socketpair()

                        clients.append(peer)
                        server.process_request(owned, "")

                    server._slots.release()
                    server.max_admission_delay_seconds = 0
                    (new, new_peer) = socket.socketpair()

                    server.process_request(new, "")
                    start.assert_called_once_with(new, "")
                    self.assertEqual(len(server.pending), 4)
                    server._slots.release()

                    for _ in range(3):
                        server._slots.release()

                    new.close()
                    new_peer.close()

                for peer in clients:
                    peer.close()

    def test_live_settings_refuse_fifo_without_blocking_the_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "settings.toml"

            os.mkfifo(settings_path)
            live = provider_proxy.LiveProxyConfiguration(settings_path)

            with self.assertRaisesRegex(ValueError, "regular file"):
                live.read()

    def test_empty_live_authorities_refuse_new_connections(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "settings.toml"

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 2\n'
                'log_level = "INFO"\n'
                '[proxy.destinations]\n'
            )

            settings = provider_proxy.LiveProxyConfiguration(settings_path).read()

            with self.assertRaises(provider_proxy.ServiceRefused):
                settings.policy.destination(
                    b"CONNECT api.example:443 HTTP/1.1\r\n"
                    b"\r\n",
                )

            settings_path.write_text(
                '[proxy]\n'
                'interface = "system"\n'
                'max_connections = 2\n'
                'log_level = "INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
                'connect_address = "invalid"\n'
            )

            with self.assertRaises(provider_proxy.ServiceRefused):
                provider_proxy.LiveProxyConfiguration(settings_path).read()

    def test_admitted_connection_uses_one_route_policy_across_reload(self):
        old = ServicePolicy.admit("mapped", ["api.example:443"], ["api.example=192.0.2.1"])
        new = ServicePolicy.admit("mapped", ["other.example:443"], ["other.example=192.0.2.2"])
        handler = object.__new__(ServiceProxyHandler)
        handler.server = SimpleNamespace(policy=old, outbound_interface="lo")

        handler.destination(
            b"CONNECT api.example:443 HTTP/1.1\r\n"
            b"\r\n",
        )

        handler.server.policy = new

        with patch.object(bound_http_proxy, "connect_bound") as connect:
            handler.connect("api.example", 443)

        connect.assert_called_once_with(
            "192.0.2.1",
            443,
            "lo",
            transport_policy=bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
        )

        later = object.__new__(ServiceProxyHandler)
        later.server = handler.server

        with self.assertRaises(provider_proxy.ServiceRefused):
            later.destination(
                b"CONNECT api.example:443 HTTP/1.1\r\n"
                b"\r\n",
            )

        later.destination(
            b"CONNECT other.example:443 HTTP/1.1\r\n"
            b"\r\n",
        )

        with patch.object(bound_http_proxy, "connect_bound") as connect:
            later.connect("other.example", 443)

        connect.assert_called_once_with(
            "192.0.2.2",
            443,
            "lo",
            transport_policy=bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
        )

    def test_entrypoint_logging_needs_no_scientific_binding_and_preserves_dependency_floor(self):
        script = """
import logging, sys
from provider_core.provider_proxy import _configure_proxy_logging
_configure_proxy_logging(sys.argv[1])
assert 'nmrnet_provider.runtime_logging' not in sys.modules
logging.getLogger('provider_core.proxy').info('proxy-info')
logging.getLogger('provider_core.proxy').debug('proxy-debug')
logging.getLogger('dependency').setLevel(logging.DEBUG)
logging.getLogger('dependency').info('dependency-info')
logging.getLogger('dependency').warning('dependency-warning')
"""

        for level in ("INFO", "DEBUG", "WARNING"):
            with self.subTest(level=level):
                completed_process = subprocess.run(
                    [sys.executable, "-B", "-c", script, level],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False
                )

                self.assertEqual(completed_process.returncode, 0, completed_process.stderr)
                self.assertEqual(completed_process.stdout, "")
                self.assertEqual(completed_process.stderr.count("proxy-info"), int(level != "WARNING"))
                self.assertEqual(completed_process.stderr.count("proxy-debug"), int(level == "DEBUG"))
                self.assertNotIn("dependency-info", completed_process.stderr)
                self.assertEqual(completed_process.stderr.count("dependency-warning"), 1)

    def test_readiness_failure_closes_the_acquired_listener_before_constructor_raises(self):
        policy = ServicePolicy.admit("external", ["api.example:443"], [])
        closed = []
        close = ServiceProxyServer.server_close

        def observe_close(server):
            close(server)
            closed.append(server.socket.fileno())

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch(
                    "provider_core.process_status.ProcessStatus.refresh",
                    side_effect=OSError("authored status failure")
                ),
                patch.object(ServiceProxyServer, "server_close", observe_close),
                self.assertRaises(OSError),
            ):
                ServiceProxyServer(
                    pathlib.Path(directory) / "proxy.sock",
                    "lo",
                    policy,
                    status_directory=pathlib.Path(directory)
                )

        self.assertEqual(closed, [-1])

    def test_exclusive_proxy_restart_replaces_only_stale_private_endpoint_and_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            (proxy_socket_path, readiness_path) = (
                pathlib.Path(directory) / "proxy.sock",
                pathlib.Path(directory) / "ready",
            )

            command = [
                sys.executable,
                "-B",
                "-c",
                "from provider_core.provider_proxy import main; main()",
                "--interface",
                "lo",
                "--mode",
                "external",
                "--authority",
                "api.example:443",
                "--socket",
                str(proxy_socket_path),
                "--ready-file",
                str(readiness_path),
                "--status-directory",
                directory,
                "--log-level",
                "INFO",
            ]

            def stop(child):
                if child.poll() is None:
                    child.kill()

                child.communicate(timeout=2)

            def wait_ready(child):
                deadline = time.monotonic() + 2

                while True:
                    self.assertIsNone(child.poll(), "Proxy exited before readiness")

                    try:
                        if readiness_path.read_bytes() == b"ready\n":
                            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                                client.settimeout(1)
                                client.connect(str(proxy_socket_path))

                                client.sendall(
                                    b"CONNECT denied.example:443 HTTP/1.1\r\n"
                                    b"\r\n",
                                )

                                self.assertIn(b"403 Forbidden", client.recv(1024))

                            self.assertIsNone(child.poll())

                            return
                    # silent-defaults: allow-contract -- Only successful serving proves readiness while the prior stale endpoint is replaced.
                    except (FileNotFoundError, ConnectionRefusedError):
                        # Before admission, the prior dead listener can still
                        # have a filesystem leaf. Only serving proves readiness.
                        pass

                    if time.monotonic() >= deadline:
                        self.fail("Proxy did not replace its retired endpoint within the test budget")

                    time.sleep(0.01)

            first = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            self.addCleanup(stop, first)
            wait_ready(first)
            previous = (proxy_socket_path.stat().st_ino, readiness_path.stat().st_ino)
            contender = subprocess.run(command, capture_output=True, timeout=2)

            self.assertNotEqual(contender.returncode, 0)
            self.assertIn(b"another proxy owns", contender.stderr)
            self.assertEqual(previous, (proxy_socket_path.stat().st_ino, readiness_path.stat().st_ino))
            self.assertIsNone(first.poll())
            first.kill()
            first.communicate(timeout=2)
            self.assertTrue(proxy_socket_path.exists())
            second = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            self.addCleanup(stop, second)
            wait_ready(second)

    def test_mapped_publication_preserves_authority_and_port_without_resolving_the_name(self):
        policy = ServicePolicy.admit("mapped", ["nmr.localhost:10443"], ["nmr.localhost=172.17.0.1"])

        self.assertEqual(
            policy.destination(
                b"CONNECT nmr.localhost:10443 HTTP/1.1\r\n"
                b"\r\n",
            )[:3],
            ("CONNECT", "nmr.localhost", 10443),
        )

        with patch.object(bound_http_proxy, "_dns_servers") as dns, patch.object(socket, "socket") as factory:
            policy.connect("nmr.localhost", 10443, "lo")

        dns.assert_not_called()
        factory.return_value.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"lo\0")
        factory.return_value.connect.assert_called_once_with(("172.17.0.1", 10443))

    def test_cli_publishes_private_complete_readiness_only_after_socket_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            (proxy_socket_path, readiness_path) = (
                pathlib.Path(directory) / "proxy.sock",
                pathlib.Path(directory) / "ready",
            )

            argv = [
                "provider_proxy",
                "--interface",
                "lo",
                "--mode",
                "external",
                "--authority",
                "api.example:443",
                "--socket",
                str(proxy_socket_path),
                "--ready-file",
                str(readiness_path),
                "--status-directory",
                directory,
                "--log-level",
                "INFO",
            ]

            def observe_ready(_server):
                self.assertEqual(readiness_path.read_bytes(), b"ready\n")
                self.assertEqual(readiness_path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(proxy_socket_path.stat().st_mode & 0o777, 0o600)

            with (
                patch.object(provider_proxy.sys, "argv", argv),
                patch.object(ServiceProxyServer, "serve_forever", observe_ready),
            ):
                provider_proxy.main()

    def test_live_config_cli_starts_before_a_log_level_is_available_on_the_command_line(self):
        """Live settings supply the log level; startup must first read that file."""

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            settings = root / "settings.toml"

            settings.write_text(
                '[proxy]\n'
                'interface="lo"\n'
                'max_connections=2\n'
                'log_level="INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            argv = [
                "provider_proxy",
                "--socket",
                str(root / "proxy.sock"),
                "--ready-file",
                str(root / "ready"),
                "--status-directory",
                directory,
                "--live-config",
                str(settings),
            ]

            def observe_route(observed_proxy):
                self.assertEqual("lo", observed_proxy.outbound_interface)

            observed_interface_bindings = []
            original_socket_option = socket.socket.setsockopt

            def observe_interface_binding(
                outbound_socket: socket.socket,
                socket_level: int,  # ruffer: ignore[same-type-keyword-only] -- socket.setsockopt requires positional callback arguments.
                socket_option: int,  # ruffer: ignore[same-type-keyword-only] -- socket.setsockopt requires positional callback arguments.
                interface_name: bytes,
            ) -> None:
                if (socket_level == socket.SOL_SOCKET) and (socket_option == socket.SO_BINDTODEVICE):
                    observed_interface_bindings.append(interface_name)

                original_socket_option(outbound_socket, socket_level, socket_option, interface_name)

            with (
                patch.object(provider_proxy.sys, "argv", argv),
                patch.object(ServiceProxyServer, "serve_forever", observe_route),
                patch.object(socket.socket, "setsockopt", observe_interface_binding),
            ):
                provider_proxy.main()

            self.assertEqual((root / "ready").read_bytes(), b"ready\n")
            self.assertEqual([b"lo\0"], observed_interface_bindings)

    def test_live_configuration_rejects_cli_route_override(self) -> None:
        """Only the admitted settings file chooses a live proxy interface."""

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            settings_path = root / "settings.toml"

            settings_path.write_text(
                '[proxy]\n'
                'interface="lo"\n'
                'max_connections=2\n'
                'log_level="INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            argv = [
                "provider_proxy",
                "--interface",
                "system",
                "--socket",
                str(root / "proxy.sock"),
                "--ready-file",
                str(root / "ready"),
                "--status-directory",
                directory,
                "--live-config",
                str(settings_path),
            ]

            with (
                patch.object(provider_proxy.sys, "argv", argv),
                self.assertRaises(SystemExit) as refusal,
            ):
                provider_proxy.main()

            self.assertEqual(2, refusal.exception.code)

    def test_missing_configured_interface_refuses_before_listener_or_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            settings_path = root / "settings.toml"
            socket_path = root / "proxy.sock"
            readiness_path = root / "ready"

            settings_path.write_text(
                '[proxy]\n'
                'interface="missing0"\n'
                'max_connections=2\n'
                'log_level="INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            argv = [
                "provider_proxy",
                "--socket",
                str(socket_path),
                "--ready-file",
                str(readiness_path),
                "--status-directory",
                directory,
                "--live-config",
                str(settings_path),
            ]

            with (
                patch.object(provider_proxy.sys, "argv", argv),
                patch("provider_core.bound_http_proxy.socket.if_nametoindex", side_effect=OSError("absent")),
                patch.object(socket.socket, "setsockopt") as set_socket_option,
                patch.object(ServiceProxyServer, "__init__") as server_constructor,
                self.assertRaises(SystemExit) as refusal,
            ):
                provider_proxy.main()

            self.assertEqual(1, refusal.exception.code)
            set_socket_option.assert_not_called()
            server_constructor.assert_not_called()
            self.assertFalse(socket_path.exists())
            self.assertFalse(readiness_path.exists())

    def test_live_route_change_is_not_applied_until_managed_restart(self) -> None:
        """A running host broker keeps its bound device until managed restart."""

        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory) / "settings.toml"

            settings_path.write_text(
                '[proxy]\n'
                'interface="lo"\n'
                'max_connections=2\n'
                'log_level="INFO"\n'
                '[proxy.destinations."api.example:443"]\n'
            )

            live_configuration = provider_proxy.LiveProxyConfiguration(settings_path)
            admitted_settings = live_configuration.read()

            proxy_server = SimpleNamespace(
                outbound_interface=admitted_settings.interface,
                policy=admitted_settings.policy,
                _slots=bound_http_proxy.ConnectionAdmission(2),
                max_admission_delay_seconds=admitted_settings.max_admission_delay_seconds,
                admission_order=admitted_settings.admission_order,
            )

            settings_path.write_text(
                '[proxy]\n'
                'interface="system"\n'
                'max_connections=1\n'
                'max_admission_delay_seconds=0\n'
                'admission_order="fifo"\n'
                'log_level="DEBUG"\n'
                '[proxy.destinations."other.example:443"]\n'
            )

            live_configuration.next_poll = 0

            with patch.object(provider_proxy.logging, "getLogger") as logger:
                live_configuration.refresh(proxy_server)

            self.assertEqual("lo", proxy_server.outbound_interface)
            self.assertIs(admitted_settings.policy, proxy_server.policy)
            self.assertEqual((0, 2), proxy_server._slots.load())
            self.assertEqual(admitted_settings.max_admission_delay_seconds, proxy_server.max_admission_delay_seconds)
            self.assertEqual(admitted_settings.admission_order, proxy_server.admission_order)
            logger.return_value.warning.assert_called_once()
            (warning_template, refusal_note) = logger.return_value.warning.call_args.args

            self.assertIn("Cannot reload proxy settings", warning_template)
            self.assertIn("managed proxy restart", str(refusal_note))

    def test_local_mapping_selects_only_the_frozen_address_without_dns(self):
        policy = ServicePolicy.admit("local", ["api.example:443", "api.example:8443"], ["api.example=192.0.2.8"])
        sentinel = object()

        with patch.object(bound_http_proxy, "connect_bound", return_value=sentinel) as connect:
            self.assertIs(policy.connect("api.example", 443, "eth0"), sentinel)

        connect.assert_called_once_with(
            "192.0.2.8",
            443,
            "eth0",
            transport_policy=bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
        )

        self.assertEqual(
            policy.destination(
                b"CONNECT api.example:8443 HTTP/1.1\r\n"
                b"\r\n",
            )[:3],
            ("CONNECT", "api.example", 8443),
        )

    def test_external_route_preserves_the_admitted_host_for_bound_resolution(self):
        policy = ServicePolicy.admit("external", ["model.example:443"], [])

        with patch.object(bound_http_proxy, "connect_bound") as connect:
            policy.connect("model.example", 443, "wlan0")

        connect.assert_called_once_with(
            "model.example",
            443,
            "wlan0",
            transport_policy=bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
        )

    def test_real_unix_listener_relays_bytes_and_preserves_client_half_close(self):
        policy = ServicePolicy.admit("local", ["api.example:443"], ["api.example=127.0.0.1"])

        with tempfile.TemporaryDirectory() as directory:
            proxy_socket_path = pathlib.Path(directory) / "proxy.sock"
            (outbound, peer) = socket.socketpair()

            with patch.object(bound_http_proxy, "connect_bound", return_value=outbound) as connect:
                with ServiceProxyServer(
                    proxy_socket_path,
                    "lo",
                    policy,
                    status_directory=pathlib.Path(directory)
                ) as server:
                    worker = threading.Thread(target=server.handle_request)

                    worker.start()

                    try:
                        with socket.socket(socket.AF_UNIX) as client, peer:
                            client.settimeout(2)
                            peer.settimeout(2)
                            client.connect(str(proxy_socket_path))

                            client.sendall(
                                b"CONNECT api.example:443 HTTP/1.1\r\n"
                                b"\r\n"
                                b"opaque-prefix",
                            )

                            self.assertEqual(
                                client.recv(4096),
                                b"HTTP/1.1 200 Connection Established\r\n"
                                b"\r\n",
                            )

                            self.assertEqual(peer.recv(4096), b"opaque-prefix")
                            client.shutdown(socket.SHUT_WR)
                            self.assertEqual(peer.recv(4096), b"")
                            peer.sendall(b"opaque-response")
                            peer.shutdown(socket.SHUT_WR)
                            self.assertEqual(client.recv(4096), b"opaque-response")
                            self.assertEqual(client.recv(4096), b"")
                    finally:
                        worker.join(2)

                    self.assertFalse(worker.is_alive())
                    self.assertEqual(proxy_socket_path.stat().st_mode & 0o777, 0o600)

                connect.assert_called_once_with(
                    "127.0.0.1",
                    443,
                    "lo",
                    transport_policy=bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
                )
