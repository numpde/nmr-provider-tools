# Port source: https://github.com/numpde/nmr-api-v1/blob/dbd81a81ee92bd04d3223f4389a26891181cc0cd/tests/repository/test_python_cache_clutter.py
# Original detector fixtures and repository assertions retained; source roots alone are local.
"""Repository posture checks for host Python cache artifacts.

Routine verification is Docker-backed, but occasional host-side Python commands
can still leave ignored bytecode behind. This check keeps those artifacts
visible so the worktree shape remains reproducible and easy to inspect.
"""

from __future__ import annotations

from tools.container_guard import require_container

require_container()

import unittest
import pathlib
import json
import tempfile

from operations.testing.repository_source import SOURCE_TREE_MANIFEST, read_source_entries

from .sources import REPOSITORY_ROOT

PYTHON_CACHE_ROOTS = ("host", "tools", "tests")

PYTHON_TOOL_CACHE_DIRS = (
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)


def _python_cache_artifacts(manifest: pathlib.Path = SOURCE_TREE_MANIFEST) -> list[str]:
    """Inspect host names so the frozen Git source cannot hide ignored clutter."""
    scanned_roots = {*PYTHON_CACHE_ROOTS, 'containers', 'src', 'packages', 'examples', 'mocks'}
    artifacts = []

    for entry in read_source_entries(manifest):
        relative_path = pathlib.PurePosixPath(entry['path'])

        if (
            ((len(relative_path.parts) == 1) and (relative_path.name in PYTHON_TOOL_CACHE_DIRS)) or
            (
                (relative_path.parts[0] in scanned_roots) and
                (
                    (relative_path.name in ('__pycache__', *PYTHON_TOOL_CACHE_DIRS)) or
                    (relative_path.suffix in ('.pyc', '.pyo'))
                )
            )
        ):
            artifacts.append(entry['path'])

    return sorted(artifacts)


class PythonCacheClutterTests(unittest.TestCase):
    maxDiff = None

    def test_ignored_cache_metadata_remains_visible_without_cache_payloads(self) -> None:
        """Snapshot filtering must not turn host bytecode clutter into a pass."""

        with tempfile.TemporaryDirectory() as directory:
            fixture_root = pathlib.Path(directory)
            manifest = fixture_root / 'source-tree.json'
            cache_paths = ['host/__pycache__', 'host/__pycache__/module.pyc', 'tests/link.pyo']

            manifest.write_text(
                json.dumps(
                    {
                        'entries': [
                            {'path': path, 'kind': 'd' if path.endswith('__pycache__') else 'f', 'exposure': 'metadata'}
                            for path in cache_paths
                        ]
                    }
                )
            )

            self.assertEqual(cache_paths, _python_cache_artifacts(manifest))
            self.assertFalse((fixture_root / 'host').exists())

    def test_scanned_python_roots_exist(self) -> None:
        missing_roots = [root_name for root_name in PYTHON_CACHE_ROOTS if not (REPOSITORY_ROOT / root_name).is_dir()]

        self.assertEqual([], missing_roots)

    def test_python_surfaces_do_not_contain_cache_artifacts(self) -> None:
        self.assertEqual([], _python_cache_artifacts())


if __name__ == "__main__":
    unittest.main()
