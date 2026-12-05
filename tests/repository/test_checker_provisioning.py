"""Check the maintained preparation caller, source identity, and image contents."""

from tools.container_guard import require_container

require_container()

import importlib.metadata
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import pathlib

from tests.repository.quality.sources import ROOT


class CheckerProvisioningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)

        for name in ("tools", "requirements", "operations", "compose", "builds"):
            shutil.copytree(ROOT / name, self.root / name)

        # The domain Make caller loads the shipped tree; capture the canonical
        # owner source there rather than depending on an installed older release.
        shutil.copytree(ROOT / "host/tools", self.root / "bootstrap/acquisition/tools")

        shutil.copytree(ROOT / "packages/type-requirements", self.root / "packages/type-requirements")
        shutil.copyfile(ROOT / "Makefile", self.root / "Makefile")

        self.environment = os.environ | {
            "PATH": f"{ROOT / 'tests/repository/fixtures/docker-context'}:{os.environ['PATH']}"
        }

    def invoke_make(self, target, *, wheelhouse, interface):
        # This test selects inputs; the native lane qualifies bootstrap builds.
        arguments = ["make", "--no-print-directory", "-o", "checks/bootstrap/build", target, "DOCKER_CONTEXT=default"]

        if wheelhouse is not None:
            arguments.append(f"WHEELHOUSE={wheelhouse}")

        if interface is not None:
            arguments.append(f"NETWORK_INTERFACE={interface}")

        return subprocess.run(
            arguments,
            cwd=self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            check=False
        )

    def test_explicit_empty_and_environment_only_selectors_do_not_authorize_acquisition(self):
        self.environment |= {
            "WHEELHOUSE": str(self.root),
            "WHEELHOUSE_INPUT": str(self.root),
            "WHEELHOUSE_INPUT_ORIGIN": "command line",
            "NETWORK_INTERFACE_INPUT": "lo",
        }

        cases = (
            ("", "lo", "WHEELHOUSE selection cancelled"),
            (None, "lo", "Supply WHEELHOUSE=<value>"),
            (str(self.root), "", "NETWORK_INTERFACE selection cancelled"),
            (str(self.root), "missing-interface", "is not an available network interface"),
        )

        for (wheelhouse, interface, diagnostic) in cases:
            with self.subTest(wheelhouse=wheelhouse, interface=interface):
                make_invocation = self.invoke_make(
                    "checks/dependencies/download",
                    wheelhouse=wheelhouse,
                    interface=interface
                )

                self.assertNotEqual(0, make_invocation.returncode)
                self.assertIn(diagnostic, make_invocation.stderr)

    def test_owned_checker_provides_make_without_ruff(self):
        self.assertIsNotNone(shutil.which("make"))
        self.assertIsNone(shutil.which("ruff"))

        with self.assertRaises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.distribution("ruff")

    def test_owned_checker_uses_the_sdk_installer_release(self):
        record = json.loads((ROOT / "requirements/installer-release.json").read_text())

        self.assertEqual(record["name"].split("-")[1], importlib.metadata.version("pip"))
