"""Startup creates explicit local owners without opening listeners or storage."""

import io
import tempfile
import unittest
import pathlib
from unittest.mock import Mock, patch

from provider_core.delivery_config import load_delivery_service
from provider_core.delivery_config import DeliveryConfigurationRejected
from provider_core import delivery_config
from provider_core.delivery_logging import DeliveryNotices
from provider_core.diagnostic_reporting import ReportingSettings
from tests.fakes.delivery_config import DeliveryConfigFiles
from tests.fakes.delivery import healthy_diagnostics


class DeliveryConfigurationTests(unittest.TestCase):
    def test_constructor_refusal_retains_the_already_admitted_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            files = DeliveryConfigFiles(directory)

            settings = ReportingSettings.from_config(
                {
                    "logging": {"level": "INFO"},
                    "diagnostics": {"operator": ["public"]},
                }
            )

            notices = DeliveryNotices(io.StringIO(), secrets=(), reporting=ReportingSettings.emergency())

            self.addCleanup(notices.close)
            failure = RuntimeError("CONSTRUCTOR_REFUSAL")

            def refuse(*args, **kwargs):
                self.assertIs(settings, notices.reporting)
                raise failure

            with (
                patch.object(ReportingSettings, "from_config", return_value=settings) as capture,
                patch.object(ReportingSettings, "load", side_effect=AssertionError("Ambient settings read")),
                patch.object(delivery_config, "DeliveryService", side_effect=refuse) as construct,
            ):
                with self.assertRaises(RuntimeError) as refused:
                    load_delivery_service(
                        files.configuration_path,
                        on_notice=notices,
                        diagnostic_status=healthy_diagnostics
                    )

            self.assertIs(failure, refused.exception)
            self.assertIs(settings, notices.reporting)
            capture.assert_called_once()
            construct.assert_called_once()
            self.assertFalse((pathlib.Path(directory) / "state").exists())

    def test_frozen_service_requires_and_applies_its_explicit_reporting_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            files = DeliveryConfigFiles(directory)
            notices = Mock()

            with patch.object(ReportingSettings, "load", side_effect=AssertionError("Ambient settings read")):
                load_delivery_service(
                    files.configuration_path,
                    on_notice=notices,
                    diagnostic_status=healthy_diagnostics
                )

            settings = notices.configure_reporting.call_args.args[0]

            self.assertEqual("INFO", settings.logging_level_name)
            self.assertEqual(ReportingSettings(), settings)

            for malformed in (
                b'',
                b'[reporting]\n',
                b'[reporting]\n'
                b'logging={level="INFO"}\n'
                b'diagnostics=[]\n'
            ):
                files.configuration_path.write_bytes(
                    files.raw.replace(b'[reporting.logging]\n'
                        b'level = "INFO"\n'
                        b'[reporting.diagnostics]\n',
                        malformed)
                )

                with self.subTest(malformed=malformed), self.assertRaises(DeliveryConfigurationRejected):
                    load_delivery_service(
                        files.configuration_path,
                        on_notice=notices,
                        diagnostic_status=healthy_diagnostics
                    )

            self.assertEqual(1, notices.configure_reporting.call_count)

    def test_original_api_grant_and_explicit_proxy_create_only_unstarted_owners(self):
        with tempfile.TemporaryDirectory() as directory:
            files = DeliveryConfigFiles(directory, socket_group_id=65532)

            service = load_delivery_service(
                files.configuration_path,
                on_notice=Mock(),
                diagnostic_status=healthy_diagnostics
            )

            (binding,) = service.bindings

            self.assertEqual(binding.endpoint.api_origin, "https://api.example")
            self.assertEqual(binding.endpoint.provider_ref, "provider:example")
            self.assertEqual(binding.api.identity.credential_ref, "credential:example")
            self.assertEqual(binding.api.expected_topology, "dev-local")
            self.assertIsNone(service.queue)
            self.assertFalse((pathlib.Path(directory) / "state").exists())
            self.assertFalse(binding.endpoint.socket_path.exists())
