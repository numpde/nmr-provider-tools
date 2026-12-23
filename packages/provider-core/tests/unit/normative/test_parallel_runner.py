"""Module workers preserve fixtures, failure status and asyncio diagnostics."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
import zipfile
import test_suite


class ParallelRunnerTests(unittest.TestCase):
    def run_fixture(self, source, workers="2", *, interrupt=False, interpreter_options: tuple[str, ...] | None = None):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tests = root / "tests"
            unit = tests / "unit"

            unit.mkdir(parents=True)
            (tests / "__init__.py").touch()
            (unit / "__init__.py").touch()
            for name in ("run_suite.py", "failure_report.py"):
                shutil.copyfile(Path(__file__).resolve().parents[2] / name, tests / name)
            shutil.copyfile(test_suite.__file__, root / "test_suite.py")
            (unit / "test_fixture.py").write_text(source)
            command = [sys.executable, "-I", "-B", str(tests / "run_suite.py"), "unit", "test*.py"]
            environment = os.environ | {"PROVIDER_CORE_TEST_WORKERS": workers}

            if interpreter_options is not None:
                admitted_archive = root / "admitted.zip"

                with zipfile.ZipFile(admitted_archive, "w") as admitted_zip:
                    admitted_zip.writestr("lane_artifact.py", "VALUE = 'admitted'\n")

                admitted_archive.chmod(0o444)
                environment["PYTHONPATH"] = str(admitted_archive)

                command = [
                    sys.executable,
                    *interpreter_options,
                    "-B",
                    str(root / "test_suite.py"),
                    str(unit),
                    "--top-level",
                    str(root),
                    "--workers",
                    workers,
                ]

            if interrupt:
                process = subprocess.Popen(
                    command,
                    cwd=root,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True
                )

                try:
                    deadline = time.monotonic() + 10

                    while not (root / "worker.pid").exists() and (time.monotonic() < deadline):
                        time.sleep(0.02)

                    self.assertTrue((root / "worker.pid").exists())
                    worker_pid = int((root / "worker.pid").read_text())
                finally:
                    process.terminate()
                    (stdout, stderr) = process.communicate(timeout=5)

                with self.assertRaises(ProcessLookupError):
                    os.kill(worker_pid, 0)

                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

            return subprocess.run(
                command,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
            )

    def test_no_site_parent_keeps_admitted_pythonpath_in_parallel_worker(self) -> None:
        """Parallel workers retain the lane-admitted archive and no-site mode."""

        suite_report = self.run_fixture(
            '''import sys, unittest
import lane_artifact
class Cases(unittest.TestCase):
    def test_options(self):
        self.assertEqual('admitted', lane_artifact.VALUE)
        self.assertEqual(1, sys.flags.no_site)
        self.assertEqual(0, sys.flags.isolated)
        self.assertTrue(sys.dont_write_bytecode)
''',
            interpreter_options=("-S",),
        )

        self.assertEqual(0, suite_report.returncode, suite_report.stdout + suite_report.stderr)
        self.assertIn("MODULE_RESULT tests.unit.test_fixture status=0", suite_report.stdout)
        self.assertIn("mode=parallel workers=2", suite_report.stdout)

    def test_isolated_no_site_parent_ignores_pythonpath_in_parallel_worker(self) -> None:
        """An isolated parent keeps hostile archive imports excluded in workers."""

        suite_report = self.run_fixture(
            '''import importlib.util, sys, unittest
class Cases(unittest.TestCase):
    def test_options(self):
        self.assertIsNone(importlib.util.find_spec('lane_artifact'))
        self.assertEqual(1, sys.flags.isolated)
        self.assertEqual(1, sys.flags.no_site)
        self.assertTrue(sys.dont_write_bytecode)
''',
            interpreter_options=("-I", "-S"),
        )

        self.assertEqual(0, suite_report.returncode, suite_report.stdout + suite_report.stderr)
        self.assertIn("MODULE_RESULT tests.unit.test_fixture status=0", suite_report.stdout)
        self.assertIn("mode=parallel workers=2", suite_report.stdout)

    def test_parent_termination_joins_worker_process(self):
        result = self.run_fixture(
            '''import unittest, os, time
from pathlib import Path
class Cases(unittest.TestCase):
    def test_wait(self):
        Path("worker.pid").write_text(str(os.getpid()))
        time.sleep(60)
''',
            interrupt=True,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_module_fixtures_and_all_cases_run_once(self):
        result = self.run_fixture('''import itertools, sys, types, unittest
import test_suite
if '--module' not in sys.argv:
    # Patch only the parent runner's reporting clock, not stdlib/subprocess time.
    test_suite.time = types.SimpleNamespace(monotonic=itertools.count(step=301).__next__)
def setUpModule():
    print("MODULE_SETUP_WITNESS")
def tearDownModule():
    print("MODULE_TEARDOWN_WITNESS")
class Cases(unittest.TestCase):
    def test_first(self): pass
    def test_second(self): pass
''')

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("MODULE_SETUP_WITNESS"), 1)
        self.assertEqual(result.stdout.count("MODULE_TEARDOWN_WITNESS"), 1)
        self.assertIn("Ran 2 tests", result.stdout)
        self.assertIn("MODULE_RESULT tests.unit.test_fixture status=0", result.stdout)
        module_result = next(line for line in result.stdout.splitlines() if line.startswith('MODULE_RESULT '))

        self.assertGreater(float(module_result.rsplit('seconds=', 1)[1]), 300)
        self.assertIn("SUITE_TIME tests/unit mode=parallel workers=2 seconds=", result.stdout)
        self.assertIn("SUITE_TIME tests/unit mode=serial seconds=", result.stdout)

    def test_worker_failure_and_asyncio_error_keep_nonzero_status(self):
        for (statement, evidence) in (
            ('self.fail("intentional failure")', "intentional failure"),
            ('logging.getLogger("asyncio").error("unowned worker error")', "Unowned asyncio ERROR"),
        ):
            with self.subTest(statement=statement):
                result = self.run_fixture(
                    f"import unittest, logging\n"
                    f"class Cases(unittest.TestCase):\n"
                    f"    def test_failure(self): {statement}\n"
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(evidence, result.stdout)
                self.assertIn("FAIL tests.unit.test_fixture", result.stderr)

    def test_serial_and_parallel_failures_retain_hidden_causes_without_private_messages(self):
        source = """import unittest
from provider_core.transport_errors import ExchangeFailed
from provider_core.upload_file import UploadFailed

class Case(unittest.TestCase):
    def test_hidden(self):
        error = ExchangeFailed("private exchange", primary=ConnectionResetError("private connection"))
        raise UploadFailed("Upload store exchange failed", cause=error) from None
"""
        for workers in ("1", "2"):
            with self.subTest(workers=workers):
                result = self.run_fixture(source, workers)
                output = result.stdout + result.stderr
                self.assertEqual(1, result.returncode, output)
                self.assertIn("Failure details for test_hidden", output)
                summary = output[output.index("=== TEST FAILURE SUMMARY"):]
                self.assertIn("ConnectionResetError", summary)
                self.assertIn("Upload store exchange failed", summary)
                self.assertNotIn("private connection", output)
                self.assertNotIn("private exchange", output)

    def test_empty_discovery_and_invalid_worker_count_fail(self):
        valid = (
            "import unittest\n"
            "class Cases(unittest.TestCase):\n"
            "    def test_ok(self): pass\n"
        )

        for (source, workers) in (("", "2"), (valid, "0")):
            with self.subTest(workers=workers):
                result = self.run_fixture(source, workers)

                self.assertNotEqual(result.returncode, 0)
