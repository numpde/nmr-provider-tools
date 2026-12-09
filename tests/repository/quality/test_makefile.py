"""Keep the SDK Make front door resistant to ambient overrides."""

from tools.container_guard import require_container

require_container()

import os
import shutil
import subprocess
import unittest

from .sources import REPOSITORY_ROOT


class MakeRecipeOwnershipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.make = shutil.which("make")

        if self.make is None:
            self.fail("make must be installed in the repository-check image")

    def test_make_limits_test_pattern_to_supported_targets(self) -> None:
        environment = os.environ | {
            "PATH": f"{REPOSITORY_ROOT / 'tests/repository/fixtures/docker-context'}:{os.environ['PATH']}"
        }

        for (target, succeeds) in (("tests/repository/quality", True), ("tests/repository", True), ("tests", False)):
            with self.subTest(target=target):
                completed_process = subprocess.run(
                    [self.make, "--dry-run", target, "DOCKER_CONTEXT=default", "TEST_PATTERN=test_makefile.py"],
                    cwd=REPOSITORY_ROOT,
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(succeeds, completed_process.returncode == 0, msg=completed_process.stderr)

    def test_recipe_macros_ignore_makeflags_assignments(self) -> None:
        makefile = (REPOSITORY_ROOT / "Makefile").read_text(encoding="utf-8")

        self.assertNotRegex(makefile, r"(?m)^define ")

        for assignment in (
            "override SHELL := bash",
            "override .SHELLFLAGS := -eu -o pipefail -c",
            "override .DEFAULT_GOAL := help",
        ):
            self.assertIn(assignment, makefile)

        makeflags_run = self._dry_run(
            "tests/repository",
            makeflags="SHELL=malicious",
        )

        self.assertEqual(0, makeflags_run.returncode, msg=makeflags_run.stderr)
        self.assertNotIn("malicious", makeflags_run.stdout)

        self.assertIn(
            "tests/repository/run.sh",
            makeflags_run.stdout,
        )

        default_goal = self._dry_run(
            None,
            makeflags=".DEFAULT_GOAL=tests/repository",
        )

        self.assertEqual(0, default_goal.returncode, msg=default_goal.stderr)
        self.assertIn("make tests", default_goal.stdout)
        self.assertNotIn("bash tests/repository/run.sh tests/repository", default_goal.stdout)

    def _dry_run(
        self,
        target: str | None,
        *,
        makeflags: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment["PATH"] = f"{REPOSITORY_ROOT / 'tests/repository/fixtures/docker-context'}:{environment['PATH']}"

        if makeflags is not None:
            environment["MAKEFLAGS"] = makeflags

        command = [self.make, "--no-print-directory", "--dry-run"]

        if target is not None:
            command.extend((target, "DOCKER_CONTEXT=default"))

        return subprocess.run(
            command,
            cwd=REPOSITORY_ROOT,
            env=environment,
            check=False,
            text=True,
            capture_output=True,
            timeout=10,
        )
