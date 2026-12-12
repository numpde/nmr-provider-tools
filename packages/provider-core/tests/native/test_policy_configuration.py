"""Policy declarations and composition must retain configurable authority."""

from __future__ import annotations

from pathlib import Path
import unittest

import provider_core
from provider_core.policy_defaults import policy_default
from tests.policy_configuration import policy_findings


class PolicyConfigurationTests(unittest.TestCase):
    def test_installed_defaults_are_shipped_and_cannot_be_mutated_by_callers(self):
        self.assertTrue(Path(provider_core.__file__).with_name("defaults.toml").is_file())
        categories = policy_default("diagnostics", "operator")

        self.assertIsInstance(categories, tuple)
        self.assertNotIn("secret", categories)

        with self.assertRaises(KeyError):
            policy_default("absent-policy", "absent-setting")

    def test_new_policy_fields_and_literal_overrides_are_discovered(self):
        source = """
from dataclasses import dataclass
@dataclass
class FuturePolicy:
    settle_seconds: float = 13
    maximum_terminal_bytes: int = 1000
def assemble(settings):
    return controller(maximum_terminal_bytes=1000, settle_seconds=settings.settle_seconds)
"""

        findings = policy_findings({Path("future.py"): source})

        self.assertEqual(
            ["settle_seconds", "maximum_terminal_bytes", "maximum_terminal_bytes"],
            [
                finding.policy_field
                for finding in findings
            ],
        )

    def test_named_literals_and_policy_method_defaults_do_not_hide_the_bypass(self):
        source = """
from dataclasses import dataclass
from contract import DEFAULT_ALLOWANCE
SHORT_WAIT = 2
@dataclass
class TransportPolicy:
    exchange_seconds: float
    maximum_bytes: int = DEFAULT_ALLOWANCE
def exchange(exchange_seconds=SHORT_WAIT):
    return channel(exchange_seconds=SHORT_WAIT)
"""

        self.assertEqual(3, len(policy_findings({Path("transport.py"): source})))

    def test_positional_policy_construction_is_checked_without_a_field_inventory(self):
        source = """
from dataclasses import dataclass
@dataclass
class FuturePolicy:
    new_capacity: int
    new_wait_seconds: float
def assemble(settings):
    return FuturePolicy(settings.new_capacity, 17)
"""

        self.assertEqual(
            ["new_wait_seconds"],
            [
                finding.policy_field
                for finding in policy_findings({Path("future.py"): source})
            ]
        )

    def test_configuration_values_and_explained_invariants_are_distinct(self):
        source = """
from dataclasses import dataclass
@dataclass
class TransportPolicy:
    exchange_seconds: float = policy_default("transport", "exchange_seconds")
def assemble(settings):
    # configuration-invariant: A readiness probe needs one row and never pages.
    probe(limit=1)
    return channel(exchange_seconds=settings.exchange_seconds)
"""

        self.assertEqual([], policy_findings({Path("transport.py"): source}))

    def test_clock_admission_is_distinct_from_unbounded_integer_metadata(self):
        source = """
def admit(settings):
    require_positive_number(settings.work_bytes)
    require_positive_number(settings.exchange_seconds)
    require_nonnegative_seconds(settings.cooldown_seconds)
    require_finite_number(settings.start_not_after)
"""

        findings = policy_findings({Path("clock.py"): source})

        self.assertEqual(["exchange_seconds"], [finding.policy_field for finding in findings])
        self.assertIn("runtime duration", findings[0].problem)

    def test_offering_identity_is_distinct_from_its_capacity_policy(self):
        source = """
from dataclasses import dataclass
@dataclass
class FutureOffering:
    identity: str
    maximum_bytes: int
def assemble(settings):
    FutureOffering("science", settings.maximum_bytes)
    FutureOffering("science", 17)
"""

        self.assertEqual(
            ["maximum_bytes"],
            [
                finding.policy_field
                for finding in policy_findings({Path("offering.py"): source})
            ]
        )

    def test_sdk_policy_does_not_reintroduce_source_defaults_or_literal_overrides(self):
        package = Path(provider_core.__file__).parent

        sources = {
            path.relative_to(package): path.read_text()
            for path in package.rglob("*.py")
            if not {"validation", "adapters"}.intersection(path.relative_to(package).parts)
        }

        findings = policy_findings(sources)

        self.assertEqual(
            [],
            findings,
            msg="\n".join(
                f"{finding.source_path}:{finding.line_number}: {finding.policy_field=}: {finding.problem}"
                for finding in findings
            ),
        )
