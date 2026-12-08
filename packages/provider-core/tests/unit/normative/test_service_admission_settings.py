"""Acquire one policy revision and keep service capacity independent of storage."""

from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import Mock

from provider_core.configuration import ConfigurationSnapshot
from provider_core.service_admission import ServiceAdmissionSettings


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
