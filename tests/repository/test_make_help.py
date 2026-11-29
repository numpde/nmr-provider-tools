"""The Make command catalog is complete and release arguments are actionable."""

from tools.container_guard import require_container

require_container()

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
        for selection, exported in (([], "<undefined> <absent>"), (["PACKAGE=nmr-diagnostics"], "<command line> <nmr-diagnostics>")):
            with self.subTest(selection=selection):
                result = subprocess.run(["make", "--no-print-directory", "-f", "Makefile", "-f", "-", "help", *selection], cwd=ROOT,
                    input=proof, capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("PACKAGE_EXPORT " + exported + "\n", result.stdout)

    def test_every_maintained_target_is_documented(self):
        content = (ROOT / "Makefile").read_text()
        declared = set(re.findall(r"(?m)^([A-Za-z][A-Za-z0-9/._-]+):(?:\s|$)", content))

        completed_process = subprocess.run(
            ("make", "--no-print-directory", "help"),
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        documented = set(re.findall(r"\bmake ([A-Za-z][A-Za-z0-9/._-]+)", completed_process.stdout))

        self.assertEqual(declared, documented)
        self.assertNotIn("Select a local Docker context", completed_process.stderr)
