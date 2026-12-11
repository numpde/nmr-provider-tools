"""Numeric requirements preserve integers without narrowing them to floats."""

import unittest

from provider_core.tools import require_finite_number, require_nonnegative_number, require_positive_number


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
