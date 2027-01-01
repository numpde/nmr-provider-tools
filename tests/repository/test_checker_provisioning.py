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

from tests.repository.fixtures.hub import issued_hub
from tests.repository.quality.sources import ROOT


class CheckerProvisioningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)

        for name in ("tools", "requirements", "operations", "compose", "builds"):
            shutil.copytree(ROOT / name, self.root / name)

        shutil.copytree(ROOT / "hub/bootstrap", self.root / "hub/bootstrap")
        hub_environment = issued_hub(self, self.root)

        shutil.copytree(ROOT / "packages/type-requirements", self.root / "packages/type-requirements")
        shutil.copyfile(ROOT / "Makefile", self.root / "Makefile")

        self.environment = (
            os.environ
            | hub_environment
            | {"PATH": f"{ROOT / 'tests/repository/fixtures/docker-context'}:{os.environ['PATH']}"}
        )

    def invoke_make(self, target, *, wheelhouse, interface):
        arguments = ["make", "--no-print-directory", target, "DOCKER_CONTEXT=default"]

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

    def test_noninteractive_acquisition_requires_usable_make_inputs(self) -> None:
        """Reject ambient inputs and unsupported routes before starting workers."""

        self.environment |= {
            "WHEELHOUSE": str(self.root),
            "WHEELHOUSE_INPUT": str(self.root),
            "WHEELHOUSE_INPUT_ORIGIN": "command line",
            "NETWORK_INTERFACE_INPUT": "lo",
            "REPRO_EXPLICIT_INPUTS": "WHEELHOUSE",
            "REPRO_WHEELHOUSE": "/ambient",
        }

        publisher_check = "tests/delivery/publisher"

        refusals = (
            ("images/acquire", None, "system", "Invalid NETWORK_INTERFACE=system"),
            ("images/acquire", None, "", "NETWORK_INTERFACE selection cancelled"),
            ("images/acquire", None, "missing-interface", "is not an available network interface"),
            (publisher_check, None, None, "Supply WHEELHOUSE="),
            (publisher_check, "", None, "WHEELHOUSE cannot be empty"),
            (publisher_check, "1", None, f"WHEELHOUSE={self.root}/1: the shared pool directory is missing"),
            ("delivery/deployment/update", "1", "missing-interface", "is not an available network interface"),
        )

        for (make_target, wheelhouse, network_interface, refusal_message) in refusals:
            with self.subTest(target=make_target, wheelhouse=wheelhouse, interface=network_interface):
                make_invocation = self.invoke_make(make_target, wheelhouse=wheelhouse, interface=network_interface)

                self.assertNotEqual(0, make_invocation.returncode)
                self.assertIn(refusal_message, make_invocation.stderr)

        self.assertFalse((self.root / "1").exists())

    def test_owned_checker_provides_make_without_ruff(self):
        lock = json.loads((ROOT / "requirements/checker.os-packages.lock").read_bytes())
        installed_make_version = subprocess.check_output(
            ["/usr/bin/dpkg-query", "--show", "--showformat=${Version}", "--", "make"], text=True,
        )

        self.assertEqual(lock["archives"]["make"]["version"], installed_make_version)
        self.assertIsNotNone(shutil.which("make"))
        self.assertIsNone(shutil.which("ruff"))

        with self.assertRaises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.distribution("ruff")

    def test_owned_checker_uses_the_sdk_installer_release(self):
        record = json.loads((ROOT / "requirements/installer-release.json").read_text())

        self.assertEqual(record["name"].split("-")[1], importlib.metadata.version("pip"))
