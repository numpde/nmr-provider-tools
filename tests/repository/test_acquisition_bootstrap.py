"""The SDK consumes a qualified source archive through the same public updater."""

from tools.container_guard import require_container

require_container()

import json
import subprocess
import sys
import unittest

from tests.repository.quality.sources import ROOT


class AcquisitionSourceTests(unittest.TestCase):
    def test_checked_in_snapshot_verifies_and_its_version_matches_the_pin(self):
        """Check snapshot integrity and version labels; the archive digest is not checked here."""
        bootstrap = ROOT / "hub/bootstrap"
        manifest = json.loads((bootstrap / "acquisition-manifest.json").read_text())
        pin = json.loads((ROOT / "hub/release.json").read_text())
        source_updater = bootstrap / "acquisition_tool/source_update.py"

        verification = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(source_updater),
                "verify",
                "--source-dir",
                str(bootstrap),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, verification.returncode, msg=verification.stderr)
        self.assertEqual(manifest["release_version"], pin["version"])
