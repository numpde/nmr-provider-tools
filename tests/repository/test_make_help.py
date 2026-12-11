"""The Make command catalog is complete and release arguments are actionable."""

from tools.container_guard import require_container

require_container()

import os
import re
import subprocess
import unittest

from tests.repository.quality.sources import ROOT


class MakeHelpTests(unittest.TestCase):
    def test_unselected_release_package_does_not_reject_normal_sdk_targets(self):
        proof = (
            ".PHONY: package-export-proof\n"
            "help: package-export-proof\n"
            "package-export-proof:\n"
            "\t@printf 'PACKAGE_EXPORT <%s> <%s>\\n' \"$${PACKAGE_INPUT_ORIGIN-absent}\" \"$${PACKAGE_INPUT-absent}\"\n"
        )

        for (selection, exported) in (
            ([], "<undefined> <absent>"),
            (["PACKAGE=nmr-diagnostics"], "<command line> <nmr-diagnostics>"),
        ):
            with self.subTest(selection=selection):
                result = subprocess.run(
                    ["make", "--no-print-directory", "-f", "Makefile", "-f", "-", "help", *selection],
                    cwd=ROOT,
                    input=proof,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("PACKAGE_EXPORT " + exported + "\n", result.stdout)

    def test_sdk_test_actions_use_common_retention_before_starting_work(self) -> None:
        """Real recipe dispatch keeps action names out of operation-name grammar."""

        command = """
source "$1"
sdk_begin() {
    printf '%s ' "$1" "$2" "$3"
    exit 0
}
sdk_main "$2"
"""

        environment = os.environ | {
            "HUB_RELEASE_ROOT": str(ROOT / "host"),
            "PACKAGE_INPUT_ORIGIN": "undefined",
            "TEST_PATTERN_INPUT_ORIGIN": "undefined",
            "FUZZ_PROFILE_INPUT_ORIGIN": "undefined",
        }

        for action in ("unit", "native", "contract", "integration", "integration/delivery", "fuzz"):
            with self.subTest(action=action):
                selected = subprocess.run(
                    [
                        "bash",
                        "-eu",
                        "-c",
                        command,
                        "sdk-operation-probe",
                        str(ROOT / "packages/provider-core/sdk_build/provider_core.sh"),
                        action,
                    ],
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

                self.assertEqual(0, selected.returncode, selected.stderr)
                self.assertEqual(["test", "provider-core", f"provider-core/{action}"], selected.stdout.split())

    def test_help_names_effective_make_targets(self):
        completed_process = subprocess.run(
            ("make", "--no-print-directory", "help"),
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        advertised_targets = set(re.findall(r"\bmake ([A-Za-z][A-Za-z0-9/._-]+)", completed_process.stdout))

        self.assertTrue(advertised_targets)

        for advertised_target in sorted(advertised_targets):
            with self.subTest(advertised_target=advertised_target):
                recipe_preview = subprocess.run(
                    ["make", "--no-print-directory", "--dry-run", advertised_target],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

                self.assertEqual(
                    0,
                    recipe_preview.returncode,
                    msg=f"{advertised_target=} must resolve through Make; {recipe_preview.stderr=}",
                )

        self.assertNotIn("Select a local Docker context", completed_process.stderr)

    def test_default_invocation_is_safe_help(self):
        default_help = subprocess.run(
            ["make", "--no-print-directory"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        explicit_help = subprocess.run(
            ["make", "--no-print-directory", "help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        self.assertEqual(0, default_help.returncode, msg=default_help.stderr)
        self.assertEqual(0, explicit_help.returncode, msg=explicit_help.stderr)
        self.assertEqual(explicit_help.stdout, default_help.stdout)

    def test_repository_has_one_make_entrypoint(self):
        make_entrypoints = [name for name in ("GNUmakefile", "makefile", "Makefile") if (ROOT / name).exists()]

        self.assertEqual(["Makefile"], make_entrypoints)
