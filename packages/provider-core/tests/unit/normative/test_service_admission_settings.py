"""Acquire one policy revision and keep service capacity independent of storage."""

from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import Mock

from provider_core.configuration import ConfigurationSnapshot
from provider_core.ownership import LiveAttemptLimits
from provider_core.service_admission import ServiceAdmissionSettings, require_admission_capacity


CONFIGURATION = b"""
[service]
maximum_preparations = 1
[service.limits]
maximum_attempts = 2
maximum_control_bytes = 262144
maximum_pending_terminal_bytes = 262144
maximum_input_bytes = 65536
[science]
identity = "original"
"""


class ServiceAdmissionSettingsTests(unittest.TestCase):
    def test_configuration_capture_keeps_policy_and_provenance_on_one_read(self):
        reader = Mock(side_effect=[CONFIGURATION, b"not the same configuration"])
        captured = ConfigurationSnapshot.load("deployment", read_file=reader)
        settings = ServiceAdmissionSettings.from_config(captured.document["service"])

        self.assertEqual(2, settings.limits.maximum_attempts)
        self.assertEqual("original", captured.document["science"]["identity"])
        self.assertEqual(CONFIGURATION, captured.revision_bytes)
        self.assertEqual(1, reader.call_count)

    def test_non_file_capture_uses_the_same_policy_decoder_and_keeps_existing_policy(self):
        document = ConfigurationSnapshot.from_toml(CONFIGURATION).document
        captured = ConfigurationSnapshot(document, b"database revision 7")
        original = ServiceAdmissionSettings.from_config(captured.document["service"])
        document["service"]["limits"]["maximum_attempts"] = 1
        following = ServiceAdmissionSettings.from_config(captured.document["service"])

        self.assertEqual(2, original.limits.maximum_attempts)
        self.assertEqual(1, following.limits.maximum_attempts)

        with self.assertRaises(FrozenInstanceError):
            original.maximum_preparations = 2

    def test_missing_deployment_limit_does_not_select_an_sdk_default(self):
        service = ConfigurationSnapshot.from_toml(CONFIGURATION).document["service"]

        del service["limits"]["maximum_input_bytes"]

        with self.assertRaisesRegex(ValueError, "maximum_input_bytes"):
            ServiceAdmissionSettings.from_config(service)

    def test_invalid_preparation_capacity_is_rejected_during_decoding(self):
        service = ConfigurationSnapshot.from_toml(CONFIGURATION).document["service"]
        service["maximum_preparations"] = 0

        with self.assertRaisesRegex(ValueError, "maximum_preparations"):
            ServiceAdmissionSettings.from_config(service)

    def test_preparation_capacity_remains_required_in_service_configuration(self):
        service = ConfigurationSnapshot.from_toml(CONFIGURATION).document["service"]

        del service["maximum_preparations"]

        with self.assertRaises(KeyError):
            ServiceAdmissionSettings.from_config(service)

    def test_terminal_allowance_defaults_from_the_sdk_profile_and_can_be_overridden(self):
        service = ConfigurationSnapshot.from_toml(CONFIGURATION).document["service"]

        self.assertEqual(131072, ServiceAdmissionSettings.from_config(service).maximum_terminal_bytes)

        service["maximum_terminal_bytes"] = 262144

        self.assertEqual(262144, ServiceAdmissionSettings.from_config(service).maximum_terminal_bytes)

    def test_service_capacity_must_admit_one_default_sized_attempt(self):
        for field in ("maximum_control_bytes", "maximum_pending_terminal_bytes"):
            with self.subTest(field=field):
                service = ConfigurationSnapshot.from_toml(CONFIGURATION).document["service"]
                service["limits"][field] = 131071

                with self.assertRaises(ValueError):
                    ServiceAdmissionSettings.from_config(service)

    def test_all_offerings_must_fit_individually_without_reserving_concurrent_capacity(self):
        limits = LiveAttemptLimits(
            maximum_attempts=8,
            maximum_control_bytes=131072,
            maximum_pending_terminal_bytes=262144,
            maximum_input_bytes=65536,
        )

        require_admission_capacity(limits, (131072, 262144))

        with self.assertRaisesRegex(ValueError, "maximum_terminal_bytes=262144"):
            require_admission_capacity(
                LiveAttemptLimits(
                    maximum_attempts=8,
                    maximum_control_bytes=131072,
                    maximum_pending_terminal_bytes=262143,
                    maximum_input_bytes=65536,
                ),
                (131072, 262144),
            )
