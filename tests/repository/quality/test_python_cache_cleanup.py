"""An explicit cache cleanup removes bytecode without masking quality failures."""

from tools.container_guard import require_container

require_container()

import subprocess
import tempfile
import unittest
import pathlib

from .sources import ROOT


class PythonCacheCleanupTests(unittest.TestCase):
    def clean(self, root, *options):
        script = ROOT / "host/tools/python_cache_clean.sh"

        return subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; shift; clean_first_party_bytecode "$@"',
                "bash",
                str(script),
                str(root),
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_check_observes_ignored_cache_paths_without_removing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            artifacts = (
                root / 'host/__pycache__/module.pyc',
                root / 'operations/__pycache__/entrypoint.pyc',
                root / 'examples/.ruff_cache/cache',
                root / '.mypy_cache/cache',
            )

            for artifact in artifacts:
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_bytes(b'preserve')

            checked = self.clean(root, '--check')

            self.assertNotEqual(0, checked.returncode)
            self.assertIn('cache_paths=', checked.stderr)

            for artifact in artifacts:
                self.assertEqual(b'preserve', artifact.read_bytes())

            for artifact in artifacts:
                artifact.unlink()
                artifact.parent.rmdir()

            self.assertEqual(0, self.clean(root, '--check').returncode)

    def test_clean_only_bytecode_inside_first_party_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "checkout"
            outside = pathlib.Path(directory) / "outside"

            outside.mkdir()
            (outside / "unrelated.pyc").write_bytes(b"outside")

            source_roots = (
                'host',
                'tools',
                'tests',
                'containers',
                'src',
                'packages',
                'operations',
                'examples',
                'mocks',
            )

            for name in source_roots:
                source = root / name

                source.mkdir(parents=True)
                (source / "top_level.pyc").write_bytes(b"compiled")
                (source / "code.py").write_text("pass\n", encoding="utf-8")
                cache = source / "nested/__pycache__"

                cache.mkdir(parents=True)
                (cache / "code.cpython-312.pyc").write_bytes(b"compiled")
                (cache / "preserve.txt").write_text("not bytecode", encoding="utf-8")
                empty = source / "other/__pycache__"

                empty.mkdir(parents=True)
                (empty / "only.pyo").write_bytes(b"compiled")

            (root / "tools/external-link").symlink_to(outside, target_is_directory=True)

            cleanup_process = self.clean(root)

            self.assertEqual(0, cleanup_process.returncode, msg=cleanup_process.stderr)

            for name in source_roots:
                source = root / name

                self.assertFalse((source / "top_level.pyc").exists())
                self.assertTrue((source / "code.py").exists())
                self.assertFalse((source / "nested/__pycache__/code.cpython-312.pyc").exists())
                self.assertTrue((source / "nested/__pycache__/preserve.txt").exists())
                self.assertFalse((source / "other/__pycache__").exists())

            self.assertTrue((root / "tools/external-link").is_symlink())
            self.assertEqual(b"outside", (outside / "unrelated.pyc").read_bytes())

    def test_rejects_symlinked_source_root_without_deleting_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "checkout"

            root.mkdir()
            target = pathlib.Path(directory) / "outside"

            target.mkdir()
            (target / "retained.pyc").write_bytes(b"untouched")
            (root / "tools").symlink_to(target, target_is_directory=True)

            cleanup_process = self.clean(root)

            self.assertNotEqual(0, cleanup_process.returncode)
            self.assertIn("symlink", cleanup_process.stderr)
            self.assertTrue((target / "retained.pyc").exists())

    def test_public_cleanup_target_does_not_require_a_docker_context(self):
        completed_process = subprocess.run(
            ["make", "--no-print-directory", "--dry-run", "checks/python-cache/clean"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("host/tools/python_cache_clean.sh", completed_process.stdout)
        self.assertNotIn("Select a local Docker context", completed_process.stderr)

        self.assertIn(
            "tests/repository/quality:\n"
            "\tbash tests/repository/run.sh tests/repository/quality",
            (ROOT / "Makefile").read_text(encoding="utf-8"),
        )

    def test_make_disables_bytecode_for_host_helpers(self):
        # Isolated interpreters still require -B; the existing launch checker
        # separately enforces that flag. Make's non-isolated helpers inherit
        # this policy even when launched by nested shell scripts.
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

        self.assertIn("override export PYTHONDONTWRITEBYTECODE := 1", makefile)
