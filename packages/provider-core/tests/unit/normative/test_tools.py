"""Numeric requirements preserve integers without narrowing them to floats."""

from asyncio import Event
from dataclasses import fields, replace
from threading import TIMEOUT_MAX
import unittest

from provider_core.batch_call import BatchPolicy
from provider_core.bound_http_proxy import ProxyTransportPolicy
from provider_core.controller import LiveStartPolicy
from provider_core.execution import ConditionRecovery, ObservationRecovery
from provider_core.hosting import OperationPolicy
from provider_core.job_service import JobServicePolicy
from provider_core.scientific_call import ErrorPolicy
from provider_core.time_limits import require_nonnegative_seconds, require_positive_seconds

from provider_core.tools import (
    require_finite_number,
    require_nonnegative_number,
    require_positive_number,
)

from provider_core.uploads import UploadRecovery


class NumericRequirementTests(unittest.TestCase):
    """Reject nonfinite floats and bools without rejecting finite large integers."""

    def test_finite_numbers_keep_their_exact_value_and_type(self) -> None:
        for number in (-(10**400), -1, 0, 1, 10**400, 1.5):
            with self.subTest(number=number):
                received = require_finite_number(number)

                self.assertEqual(number, received)
                self.assertIs(type(number), type(received))

    def test_sign_requirements_accept_large_finite_integers(self) -> None:
        large_integer = 10**400

        self.assertEqual(large_integer, require_positive_number(large_integer))
        self.assertEqual(large_integer, require_nonnegative_number(large_integer))
        self.assertEqual(0, require_nonnegative_number(0))

        for requirement in (require_positive_number, require_nonnegative_number):
            with self.subTest(requirement=requirement.__name__):
                with self.assertRaises(ValueError):
                    requirement(-large_integer)

    def test_nonfinite_floats_are_rejected_by_each_requirement(self) -> None:
        for requirement in (require_finite_number, require_positive_number, require_nonnegative_number):
            for number in (float('inf'), float('-inf'), float('nan')):
                with self.subTest(requirement=requirement.__name__, number=number):
                    with self.assertRaises(ValueError):
                        requirement(number)

    def test_non_numeric_types_including_bools_remain_type_errors(self) -> None:
        for requirement in (require_finite_number, require_positive_number, require_nonnegative_number):
            for number in (True, False, None, 'private-value', []):
                with self.subTest(requirement=requirement.__name__, number_type=type(number)):
                    with self.assertRaises(TypeError):
                        requirement(number)

    def test_seconds_helpers_preserve_values_and_bound_native_waits(self) -> None:
        for (requirement, valid_values) in (
            (require_positive_seconds, (1, 1.5, TIMEOUT_MAX)),
            (require_nonnegative_seconds, (0, 1, 1.5, TIMEOUT_MAX)),
        ):
            for seconds in valid_values:
                with self.subTest(requirement=requirement.__name__, seconds=seconds):
                    received = requirement(seconds)

                    self.assertEqual(seconds, received)
                    self.assertIs(type(seconds), type(received))

            for invalid_seconds in (10**400, TIMEOUT_MAX + 1, float("inf"), float("nan"), True):
                with self.subTest(requirement=requirement.__name__, seconds=invalid_seconds):
                    with self.assertRaises((TypeError, ValueError)):
                        requirement(invalid_seconds)

    def test_public_policy_seconds_fields_refuse_native_wait_overflow(self) -> None:
        observer = lambda *_arguments: None

        policies = (
            OperationPolicy(
                queue_stop_request_seconds=1,
                execution_stop_request_seconds=1,
                cleanup_overdue_flag_seconds=1,
                reject_encoded_input_over_bytes=16,
                reject_encoded_result_over_bytes=16,
            ),
            ErrorPolicy(),
            BatchPolicy(
                maximum_entries=1,
                collection_seconds=1,
                maximum_queued_input_bytes=16,
                maximum_entry_input_bytes=16,
            ),
            ProxyTransportPolicy(),
            ObservationRecovery(1, 1, observer, observer),
            ConditionRecovery(1, 1, observer, observer),
            UploadRecovery(1, 1, 2, Event(), observer),
            JobServicePolicy(1, 1, 1, 1, 1),
            LiveStartPolicy(1, observer, observer),
        )

        for policy in policies:
            for field in fields(policy):
                if not field.name.endswith("_seconds"):
                    continue

                for invalid_seconds in (10**400, float("inf"), float("nan"), True):
                    with self.subTest(policy=type(policy).__name__, field=field.name, seconds=invalid_seconds):
                        with self.assertRaises((TypeError, ValueError)):
                            replace(policy, **{field.name: invalid_seconds})

    def test_large_integer_metadata_retains_its_existing_contract(self) -> None:
        large_integer = 10**400

        self.assertEqual(large_integer, require_positive_number(large_integer))
        self.assertEqual(large_integer, require_nonnegative_number(large_integer))
