"""Outbox policy reload changes future admissions and retries without dropping work."""

import tempfile
import unittest
import asyncio
import contextlib
import io
import json
import pathlib
import tomllib
from types import SimpleNamespace
from unittest.mock import Mock, patch

from provider_core.api_config import api_settings_with_material
from provider_core.delivery_handoff import DeliveryHandoff
from provider_core.delivery_store import DeliveryFull, DeliveryQueue, QueueLimits
from provider_core.shared_delivery_config import SharedDeliveryConfiguration
from provider_core.shared_delivery_ipc import SharedDeliverySocket
from provider_core.shared_delivery_service import SharedDeliveryService
from provider_core import shared_delivery_service
from provider_core import delivery_discard
from provider_core import delivery_main
from provider_core.delivery_logging import DeliveryNotices
from provider_core.diagnostic_reporting import DiagnosticSettings, ReportingSettings
from tests.fakes.credential import document, encoded
from tests.fakes.delivery import outcome


class SharedDeliveryConfigurationTests(unittest.TestCase):
    def write_settings(self, path, diagnostics="", maximum_connections=32, configuration_refresh_seconds=5):
        path.write_text(
            f'[outbox]\n'
            f'provider_items=2\n'
            f'provider_bytes=8192\n'
            f'total_items=4\n'
            f'total_bytes=16384\n'
            f'maximum_connections={maximum_connections}\n'
            f'configuration_refresh_seconds={configuration_refresh_seconds}\n'
            f'retry_initial_seconds=1\n'
            f'retry_max_seconds=5\n'
            f'log_level="INFO"\n' + diagnostics
        )

    def test_one_document_captures_severity_and_disclosure_without_ambient_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "operator.toml"

            self.write_settings(path)
            defaults = SharedDeliveryConfiguration(path).read()

            self.assertEqual(DiagnosticSettings(), defaults.reporting.diagnostic_categories)

            self.write_settings(path,
                '[logging]\n'
                'level="ERROR"\n'
                '[diagnostics]\n'
                'operator=["public"]\n')

            with patch.object(ReportingSettings, "load", side_effect=AssertionError("Ambient settings read")):
                restricted = SharedDeliveryConfiguration(path).read()

            self.assertEqual("INFO", restricted.reporting.logging_level_name)
            self.assertEqual(["public"], restricted.reporting.as_config()["diagnostics"]["operator"])
            self.assertNotEqual(defaults.reporting, restricted.reporting)

            for diagnostics in (
                '[diagnostics]\n'
                'operator=["secret"]\n',
                '[diagnostics]\n'
                'operator="public"\n'
            ):
                self.write_settings(path, diagnostics)

                with self.subTest(diagnostics=diagnostics), self.assertRaises(ValueError):
                    SharedDeliveryConfiguration(path).read()

            self.write_settings(path)
            path.write_text('diagnostics=[]\n' + path.read_text())

            with self.assertRaises(ValueError):
                SharedDeliveryConfiguration(path).read()

    def test_intake_capacity_is_captured_from_the_same_outbox_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "operator.toml"

            self.write_settings(path, maximum_connections=3, configuration_refresh_seconds=0.25)
            live = SharedDeliveryConfiguration(path)
            settings = live.read()

            self.assertEqual(3, settings.maximum_connections)
            self.assertEqual(0.25, settings.configuration_refresh_seconds)

            service = SharedDeliveryService(
                pathlib.Path(directory) / "state",
                limits=settings.limits,
                socket=SharedDeliverySocket(pathlib.Path(directory) / "delivery.sock", None),
                proxy_socket=pathlib.Path(directory) / "proxy.sock",
                ipc_io_timeout_seconds=1,
                maximum_connections=settings.maximum_connections,
                configuration_refresh_seconds=settings.configuration_refresh_seconds,
                retry_initial_seconds=settings.retry_initial_seconds,
                retry_max_seconds=settings.retry_max_seconds,
                on_notice=Mock(),
                diagnostic_status=Mock(),
                live_configuration=live,
            )

            self.assertEqual(3, service.maximum_connections)
            self.assertEqual(0.25, service.configuration_refresh_seconds)

            with patch.object(shared_delivery_service.time, "monotonic", return_value=10):
                service._reload()

            self.assertEqual(10.25, service.next_reload)

            service.inbox = Mock()

            self.write_settings(path, maximum_connections=4, configuration_refresh_seconds=0.5)
            replacement = live.read()

            service._apply_settings(replacement)

            service.inbox.set_maximum_connections.assert_called_once_with(4)
            self.assertEqual(4, service.maximum_connections)
            self.assertEqual(0.5, service.configuration_refresh_seconds)

            self.write_settings(path, maximum_connections=0)

            with self.assertRaises(ValueError):
                SharedDeliveryConfiguration(path).read()

            self.write_settings(path, configuration_refresh_seconds=0)

            with self.assertRaises(ValueError):
                SharedDeliveryConfiguration(path).read()

    def test_startup_source_failure_reports_once_using_named_emergency_policy(self):
        output = io.StringIO()

        arguments = [
            "delivery_main",
            "--shared-config",
            "/missing/shared.toml",
            "--state-directory",
            "/state",
            "--socket",
            "/run/delivery.sock",
            "--proxy-socket",
            "/run/proxy.sock",
            "--request-seconds",
            "1",
            "--status-directory",
            "/run/status",
        ]

        with (
            patch("sys.argv", arguments),
            contextlib.redirect_stderr(output),
            patch.object(SharedDeliveryConfiguration, "read", side_effect=ValueError("PRIVATE_SOURCE_CONTENT")) as read,
            patch.object(ReportingSettings, "load", side_effect=AssertionError("Recursive settings read")),
        ):
            status = delivery_main.main()

        self.assertEqual(1, status)
        self.assertEqual(1, read.call_count)
        document = json.loads(output.getvalue())

        self.assertEqual("emergency", document["reporting_policy"])
        self.assertEqual("ValueError", document["failure"]["exception_type"])
        self.assertNotIn("PRIVATE_SOURCE_CONTENT", output.getvalue())

    def test_reload_refusal_uses_last_good_disclosure_and_preserves_queue_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path = root / "operator.toml"

            self.write_settings(path,
                '[diagnostics]\n'
                'operator=["public"]\n')

            live = SharedDeliveryConfiguration(path)
            settings = live.read()
            output = io.StringIO()
            notices = DeliveryNotices(output, secrets=(), reporting=settings.reporting)

            self.addCleanup(notices.close)

            service = SharedDeliveryService(
                root / "state",
                limits=settings.limits,
                socket=SharedDeliverySocket(root / "delivery.sock", None),
                proxy_socket=root / "proxy.sock",
                ipc_io_timeout_seconds=1,
                retry_initial_seconds=1,
                retry_max_seconds=5,
                on_notice=notices,
                diagnostic_status=notices.status,
                live_configuration=live,
            )

            path.write_text('[diagnostics]\n'
                'operator=["secret"]\n')

            with (
                patch.object(live, "read", wraps=live.read) as read,
                patch.object(ReportingSettings, "load", side_effect=AssertionError("Recursive settings read")),
            ):
                service._reload()

            self.assertEqual(1, read.call_count)
            self.assertIs(settings.reporting, notices.reporting)
            self.assertEqual(settings.limits, service.limits)
            self.assertEqual("delivery_reload_failed", json.loads(output.getvalue())["event"])
            self.assertNotIn("secret", output.getvalue())

    def test_constructor_refusal_uses_the_admitted_snapshot_without_rereading(self):
        for (diagnostics, disclosed) in (
            (
                '[diagnostics]\n'
                'operator=["public"]\n',
                False
            ),
            (
                '[diagnostics]\n'
                'operator=["public","external"]\n',
                True
            ),
        ):
            with self.subTest(disclosed=disclosed), tempfile.TemporaryDirectory() as directory:
                path = pathlib.Path(directory) / "operator.toml"

                self.write_settings(path, diagnostics)
                output = io.StringIO()
                (snapshots, constructor_notices) = ([], [])
                original_read = SharedDeliveryConfiguration.read

                def capture(source):
                    settings = original_read(source)

                    snapshots.append(settings)

                    return settings

                failure = RuntimeError("EXTERNAL_CONSTRUCTOR_DETAILS")

                failure.add_note("EXTERNAL_CONSTRUCTOR_NOTE")

                def refuse(*args, **kwargs):
                    constructor_notices.append(kwargs["on_notice"])
                    self.assertIs(snapshots[0].reporting, kwargs["on_notice"].reporting)
                    raise failure

                arguments = [
                    "delivery_main",
                    "--shared-config",
                    str(path),
                    "--state-directory",
                    "/state",
                    "--socket",
                    "/run/delivery.sock",
                    "--proxy-socket",
                    "/run/proxy.sock",
                    "--request-seconds",
                    "1",
                    "--status-directory",
                    "/run/status",
                ]

                with (
                    patch("sys.argv", arguments),
                    contextlib.redirect_stderr(output),
                    patch.object(SharedDeliveryConfiguration, "read", autospec=True, side_effect=capture) as read,
                    patch.object(delivery_main, "SharedDeliveryService", side_effect=refuse) as construct,
                    patch.object(ReportingSettings, "load", side_effect=AssertionError("Recursive settings read")),
                ):
                    status = delivery_main.main()

                self.assertEqual(1, status)
                read.assert_called_once()
                construct.assert_called_once()
                self.assertIs(snapshots[0].reporting, constructor_notices[0].reporting)
                document = json.loads(output.getvalue())

                self.assertEqual("configured", document["reporting_policy"])
                self.assertEqual("RuntimeError", document["failure"]["exception_type"])
                self.assertNotIn("EXTERNAL_CONSTRUCTOR_DETAILS", output.getvalue())
                self.assertEqual(disclosed, "EXTERNAL_CONSTRUCTOR_NOTE" in output.getvalue())

    def test_operator_can_inspect_held_legacy_rows_using_shared_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            config = root / "settings.toml"

            config.write_text(
                '[outbox]\n'
                'provider_items = 2\n'
                'provider_bytes = 8192\n'
                'total_items = 4\n'
                'total_bytes = 16384\n'
                'retry_initial_seconds = 1\n'
                'retry_max_seconds = 5\n'
                'log_level = "INFO"\n'
            )

            queue = DeliveryQueue(root, limits=QueueLimits(2, 8192, 4, 16384))
            delivery_outcome = outcome()

            queue.enqueue(delivery_outcome)
            queue.hold_legacy_rows()
            queue.enqueue(outcome(suffix="1"))
            queue.close()
            output = io.StringIO()

            argv = [
                "delivery_discard",
                "--shared-config",
                str(config),
                "--state-directory",
                str(root),
                "--api-origin",
                delivery_outcome.api_origin,
                "--provider-ref",
                delivery_outcome.provider_ref,
                "--list-held",
            ]

            with patch("sys.argv", argv), contextlib.redirect_stdout(output):
                delivery_discard.main()

            inventory_report = json.loads(output.getvalue())

            self.assertEqual(
                inventory_report["held"][0]["execution_attempt_ref"],
                delivery_outcome.execution_attempt_ref
            )

            self.assertEqual(
                inventory_report["pending"][0]["execution_attempt_ref"],
                outcome(suffix="1").execution_attempt_ref
            )

            self.assertNotIn("SCIENTIFIC_PAYLOAD_NEEDLE", output.getvalue())

    def test_atomic_reload_changes_admission_and_worker_retry_retains_last_good(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            (root / "state").mkdir(mode=0o700)
            settings_path = root / "settings.toml"

            def write(target, provider_item_limit, retry):
                target.write_text(
                    f'[outbox]\n'
                    f'provider_items = {provider_item_limit}\n'
                    f'provider_bytes = 8192\n'
                    f'total_items = 4\n'
                    f'total_bytes = 16384\n'
                    f'retry_initial_seconds = {retry}\n'
                    f'retry_max_seconds = 10\n'
                    f'log_level = "INFO"\n'
                )

            write(settings_path, 1, 1)
            live = SharedDeliveryConfiguration(settings_path)
            settings = live.read()
            notices = Mock()

            service = SharedDeliveryService(
                root / "state",
                limits=settings.limits,
                socket=SharedDeliverySocket(root / "delivery.sock", None),
                proxy_socket=root / "proxy.sock",
                ipc_io_timeout_seconds=1,
                retry_initial_seconds=1,
                retry_max_seconds=10,
                on_notice=notices,
                diagnostic_status=Mock(),
                live_configuration=live,
            )

            service.queue = DeliveryQueue(root / "state", limits=settings.limits)

            self.addCleanup(service.queue.close)
            worker = SimpleNamespace(retry_initial_seconds=1, retry_max_seconds=10, policy_changed=asyncio.Event())
            service.workers[("https://api.example", "provider:example")] = worker

            fields = {
                "origin": "https://api.example",
                "profile": "dev-local",
                "topology": "dev-local",
                "provider_ref": "provider:example",
                "exchange_seconds": 1,
                "retirement_seconds": 1,
                "credential_file": "/gone/key",
            }

            (_, _, material) = api_settings_with_material(fields, Mock(return_value=encoded(document())))
            first = DeliveryHandoff(outcome(provider="provider:example"), material)
            second = DeliveryHandoff(outcome(provider="provider:example", suffix="1"), material)

            service.queue.enqueue_handoff(first)

            with self.assertRaises(DeliveryFull):
                service.queue.enqueue_handoff(second)

            replacement = root / "replacement.toml"

            write(replacement, 2, 3)
            replacement.replace(settings_path)
            service._reload()
            self.assertEqual(worker.retry_initial_seconds, 3)
            self.assertEqual(service.queue.enqueue_handoff(second), second.acceptance())
            settings_path.write_text("[outbox\n")
            service.next_reload = 0

            service._reload()
            self.assertEqual(service.queue.limits.provider_items, 2)
            self.assertEqual(worker.retry_initial_seconds, 3)
            self.assertEqual(len(service.queue.inventory("https://api.example", "provider:example")), 2)
            self.assertEqual(notices.call_args.args[1]["event"], "delivery_reload_failed")
            self.assertIsInstance(notices.call_args.args[0].__cause__, tomllib.TOMLDecodeError)
