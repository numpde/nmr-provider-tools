"""Check repository conventions against authored sources and maintained targets.

NMRPeak supplies the hierarchical test aggregate; Magnet supplies recursive
production-source inventories with narrow, documented ownership exceptions:
https://github.com/numpde/nmrpeak-repro/blob/f8055ab1065795fd46f8c1539e894cf9773f5495/Makefile#L87-L102
https://github.com/numpde/magnet-deploy/blob/2d4ee50b0359e71900fce9289ea01f46d0f41249/tests/repository/test_provider_event_logging_posture.py#L34-L94
This suite inspects source without importing scientific dependencies. Its own
execution remains inside the maintained container, just like the unit suite.
"""

from tools.container_guard import require_container

require_container()

import ast
import os
import subprocess
import sys
import re
import tempfile
import unittest
import pathlib

from tests.repository.quality.sources import ROOT, is_skipped, iter_repo_text_files, read_text, repo_path, source_files


# silent-defaults: allow-contract -- Ordinary modules require the guard; the explicit package-marker option permits only empty or docstring-only markers; proof=tests/repository/test_conventions.py::ConventionDetectionTests.test_only_empty_or_documentation_package_markers_are_exempt


def make_targets(source):
    """Read literal root-Makefile targets; recipes and variable assignments are excluded."""
    targets = {}

    for line in source.splitlines():
        match = re.match(r"^([A-Za-z0-9_./% -]+):(?!=)(.*)$", line)

        if (match) and (not match[1].startswith(".")):
            for name in match[1].split():
                targets[name] = match[2].split("#", 1)[0].split()

    return targets


def boundary_imports(root):
    """Report host imports of contained code and reverse production imports."""
    violations = []

    for (directory, forbidden) in (
        (root / "host", "tools"),
        (root / "operations", "tools"),
        (root / "tools", "host"),
        (root / "tools", "operations"),
    ):
        for source_path in source_files(root=root, patterns=(f"{directory.relative_to(root)}/**/*.py",)):
            if not source_path.is_relative_to(directory):
                continue

            # These operations run in the checker container
            if source_path in (
                root / "operations/checker/image/dependencies.py",
                root / "operations/delivery/build_inputs.py",
                root / "operations/release/qualify.py",
            ):
                continue

            for statement in ast.walk(ast.parse(source_path.read_text())):
                if isinstance(statement, ast.ImportFrom):
                    modules = (statement.module,)
                elif isinstance(statement, ast.Import):
                    modules = [alias.name for alias in statement.names]
                else:
                    continue

                if any(((module is not None) and (module.split(".", 1)[0] == forbidden)) for module in modules):
                    violations.append(str(source_path.relative_to(root)))

    return sorted(set(violations))


class RepositoryConventionTests(unittest.TestCase):
    def test_actual_container_guards_admit_only_the_launcher_marker(self):
        guard_cases = (
            (ROOT, "tools.container_guard", "NMR_PROVIDER_TOOLS_IN_CONTAINER"),
            (ROOT / "packages/provider-core/src", "provider_core.container_guard", "PROVIDER_CORE_IN_CONTAINER"),
        )

        guard_program = "import importlib,sys; sys.path.insert(0,sys.argv[1]); importlib.import_module(sys.argv[2]).require_container()"

        for (source_root, guard_module, marker_name) in guard_cases:
            for marker_value in (None, "0", "1"):
                with self.subTest(guard_module=guard_module, marker_value=marker_value):
                    child_environment = dict(os.environ)

                    child_environment.pop(marker_name, None)

                    if marker_value is not None:
                        child_environment[marker_name] = marker_value

                    admission = subprocess.run(
                        [sys.executable, "-I", "-B", "-c", guard_program, str(source_root), guard_module],
                        env=child_environment,
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )

                    self.assertEqual(0 if marker_value == "1" else 1, admission.returncode, msg=admission.stderr)
                    self.assertEqual("", admission.stdout)

                    if marker_value != "1":
                        self.assertIn("maintained", admission.stderr)

    def test_effectful_sdk_imports_refuse_an_unadmitted_launcher(self):
        child_environment = dict(os.environ)

        child_environment.pop("PROVIDER_CORE_IN_CONTAINER", None)
        import_program = "import importlib,sys; sys.path.insert(0,sys.argv[1]); importlib.import_module(sys.argv[2])"

        for module_name in ("process_worker", "process_host", "execution", "delivery_main", "provider_proxy"):
            with self.subTest(module_name=module_name):
                admission = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        import_program,
                        str(ROOT / "packages/provider-core/src"),
                        "provider_core." + module_name,
                    ],
                    env=child_environment,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

                self.assertEqual(1, admission.returncode, msg=admission.stderr)
                self.assertEqual("", admission.stdout)
                self.assertIn("contained launcher", admission.stderr)

    def test_host_and_contained_code_have_distinct_execution_roots(self):
        self.assertTrue(list((ROOT / "host").rglob("*.sh")))
        self.assertTrue(list((ROOT / "host").rglob("*.py")))
        self.assertEqual([], list((ROOT / "tools").rglob("*.sh")))
        self.assertFalse((ROOT / "acquisition_tool").exists())
        self.assertEqual([], boundary_imports(ROOT))

    def test_test_aggregate_includes_repository_checks(self):
        targets = make_targets((ROOT / "Makefile").read_text())

        self.assertTrue(targets, msg="Makefile target inventory is empty")

        self.assertTrue({"tests/repository"} <= targets.keys())
        self.assertTrue({"tests/repository"} <= set(targets["tests"]))


class ConventionDetectionTests(unittest.TestCase):
    def test_boundary_imports_detect_crossing_in_either_direction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            host = root / "host/tasks.py"
            contained = root / "tools/tasks.py"

            host.parent.mkdir()
            contained.parent.mkdir()
            host.write_text("from tools.core_environment import release\n")
            contained.write_text("import host.tools.engine_cache_gc\n")
            self.assertEqual(["host/tasks.py", "tools/tasks.py"], boundary_imports(root))

    def test_target_parser_ignores_recipes_and_assignments(self):
        targets = make_targets(
            ".PHONY: test test/unit\n"
            "ROOT := /workspace\n"
            "test: test/unit test/repository\n"
            "\techo unexpected: text\n"
            "test/unit test/repository:\n",
        )

        self.assertEqual({"test": ["test/unit", "test/repository"], "test/unit": [], "test/repository": []}, targets)


if __name__ == "__main__":
    unittest.main()


class RepositoryBoundaryTests(unittest.TestCase):
    """Keep private credential text and path indirection out of public source."""

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_secret_text_patterns_are_absent(self):
        secret_patterns = (
            re.compile("GITHUB_" + "ACCESS_TOKEN"),
            re.compile(r"github_pat_[A-Za-z0-9_]+"),
            re.compile(r"ghp_[A-Za-z0-9_]{20,}"),
            re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
        )

        findings = []

        for source_path in iter_repo_text_files():
            for (line_number, line) in enumerate(read_text(source_path).splitlines(), start=1):
                if any(pattern.search(line) for pattern in secret_patterns):
                    findings.append(f"{source_path=} contains a secret pattern at {line_number=}")

        self.assertEqual([], findings, msg="\n".join(findings))

    def test_first_party_paths_do_not_use_symlinks(self) -> None:
        failures: list[str] = []

        # Docker bind mounts, staged workspaces, and CAM publication tools all
        # reason about repository paths before giving any lane write authority.
        # Keep first-party paths real; dependency/install trees are separate
        # materialized outputs with their own integrity checks.
        for candidate_path in repo_path(".").rglob("*"):
            if is_skipped(candidate_path):
                continue

            if candidate_path.is_symlink():
                failures.append(f"{candidate_path=} must be a real first-party path")

        if failures:
            self.fail("\n".join(failures))
