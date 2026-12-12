"""Complete authored image source discovery and independent reviewed inventory.

The checker reads public source trees through the repository launcher.
Its mount-completeness assertion inspects the printed grants without contacting
the container engine; image construction has separate provisioning checks.
"""

from tools.container_guard import require_container

require_container()

# Port source: https://github.com/numpde/nmr-api-v1/blob/dbd81a81ee92bd04d3223f4389a26891181cc0cd/tests/repository/test_source_inventory.py
# The four original discovery/error fixture scenarios are retained. Container exact inventory,
# independent authority and deterministic diagnostic serialization retained.
# There are no checked-in Compose service/build files. Generated runtime recipes
# have separate rendering and deployment checks; this inventory owns image sources.
import re

import json

import shlex
import subprocess
import tempfile
import unittest
import pathlib
from unittest.mock import patch

from operations.testing.repository_source import PRIVATE_ROOT_ENTRIES, SOURCE_TREE_MANIFEST, read_source_entries

from . import sources
from .source_inventory import SourceInventoryError, discover_source_files, inventory_delta, require_exact_inventory
from .sources import ROOT


def has_external_frontend(source):
    """Reject frontend directives even when hidden behind introductory comments."""

    return (re.search(r"(?im)^\s*#\s*syntax\s*=", source) is not None)


def root_entry_visibility_findings(manifest, root):
    """Check frozen source bodies and explicit metadata-only host entries."""
    expected = {}
    findings = []

    for entry in read_source_entries(manifest):
        (relative_path, kind, exposure) = (entry['path'], entry['kind'], entry['exposure'])
        source_entry = root / relative_path
        root_entry = ('/' not in relative_path)

        if root_entry:
            expected[relative_path] = kind

            if (relative_path not in PRIVATE_ROOT_ENTRIES) and (kind not in {'f', 'd'}):
                findings.append(f'{source_entry=}: public source root is not a regular file or directory')
                continue

        if exposure == 'metadata':
            if source_entry.exists() or source_entry.is_symlink():
                findings.append(f'{source_entry=}: metadata-only host entry is exposed to repository checks')

            continue

        if not source_entry.exists() and not source_entry.is_symlink():
            findings.append(f'{source_entry=}: captured public source is invisible to repository checks')
        elif (
            ((kind == 'l') != source_entry.is_symlink()) or
            ((kind == 'f') and not source_entry.is_file()) or
            ((kind == 'd') and not source_entry.is_dir()) or
            (kind == 'o')
        ):
            findings.append(f'{source_entry=}, {kind=}: visible source type disagrees with host inventory')

    for root_entry_path in sorted(root.iterdir()):
        if root_entry_path.name not in expected:
            findings.append(f'{root_entry_path=}: visible root entry is absent from host inventory')

    return findings


class SourceInventoryUnitTests(unittest.TestCase):
    def test_python_fixtures_are_excluded_from_regular_source_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            fixture_names = (
                "host/example.py.fixture",
                "tests/repository/fixtures/example.py.fixture",
                "examples/provider/tests/example.py.fixture",
                "unowned/example.py.fixture",
                "tools/release-artifacts/example.py.fixture",
            )

            private_names = (
                ".git/example.py.fixture",
                "secrets/example.py.fixture",
                "tests/secrets/example.py.fixture",
                "tests/deployment/secrets/example.py.fixture",
                "host/secrets/example.py.fixture",
                "release-artifacts/example.py.fixture",
                "bootstrap/example.py.fixture",
                ".venv/example.py.fixture",
            )

            for fixture_name in (*fixture_names, *private_names):
                fixture_path = root / fixture_name

                fixture_path.parent.mkdir(parents=True, exist_ok=True)
                fixture_path.write_text("pass\n", encoding="utf-8")

            for private_name in private_names:
                (root / private_name.removesuffix(".fixture")).write_text("pass\n", encoding="utf-8")

            (root / "host/linked.py.fixture").symlink_to(root / "secrets/example.py.fixture")
            (root / "host/linked.py").symlink_to(root / "secrets/example.py")
            (root / "linked").symlink_to(root / "secrets", target_is_directory=True)

            with patch.object(sources, "ROOT", root):
                self.assertEqual(first=[], second=sources.iter_repo_text_files())
                self.assertEqual(first=[], second=sources.source_files(root=root, patterns=("linked/*",)))
                self.assertEqual(first=[], second=sources.source_files(root=root, patterns=("**/*",)))
                self.assertEqual(first=[], second=sources.source_files(root=root, patterns=("**/*.py.fixture",)))
                self.assertTrue(sources.is_python_source(source_path=root / fixture_names[0]))
                self.assertEqual("pass\n", sources.read_text(root / fixture_names[0]))

                ordinary_source = root / "host/ordinary.py"

                ordinary_source.write_text("pass\n", encoding="utf-8")
                self.assertTrue(sources.is_python_source(source_path=ordinary_source))

                self.assertEqual(
                    first=[ordinary_source],
                    second=sources.source_files(root=root, patterns=("host/*.py",))
                )

                self.assertEqual(first=[ordinary_source], second=sources.source_files(root=root, patterns=("**/*",)))

                self.assertEqual(
                    first=[],
                    second=sources.source_files(
                        root=root,
                        patterns=("host/*.py",),
                        exclude_parts=frozenset({"host", "tests"}),
                        exclude_repo_paths=frozenset({pathlib.Path("host/ordinary.py")}),
                        exclude_subtrees=(pathlib.Path("host"),),
                    ),
                )

    def test_workflow_outputs_are_private_only_at_checkout_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            private = root / "release-artifacts/private.txt"
            authored = root / "tools/release-artifacts/authored.sh"
            retained = root / "tmp/operation/inputs/captured.py"
            nested = root / "tools/tmp/authored.py"

            for fixture_path in (private, authored, retained, nested):
                fixture_path.parent.mkdir(parents=True)
                fixture_path.write_text("fixture\n")

            with patch.object(sources, "ROOT", root):
                observed = sources.iter_repo_text_files()

            self.assertNotIn(private, observed)
            self.assertIn(authored, observed)
            self.assertNotIn(retained, observed)
            self.assertIn(nested, observed)

            with patch.object(sources, "ROOT", root):
                subtree_sources = sources.source_files(root=root / 'tools', patterns=('**/*.py',))

            self.assertIn(nested, subtree_sources)

    def test_frontend_ownership_rejects_pinned_and_unpinned_registry_directives(self):
        self.assertFalse(has_external_frontend("# Local engine frontend.\n"
            "FROM base@sha256:hash\n"))

        for directive in ("# syntax=docker/dockerfile:1", "# SYNTAX = docker/dockerfile:1@sha256:" + "a" * 64):
            self.assertTrue(has_external_frontend("# Introduction.\n" + directive + ("\n"
                "FROM base\n")))

    def test_root_visibility_reports_new_source_caches_and_hidden_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / 'public'

            root.mkdir()

            (root / "tools").mkdir()
            (root / "stale.txt").write_text("fixture")
            manifest = pathlib.Path(directory) / 'entries.json'

            manifest.write_text(
                json.dumps(
                    {
                        'entries': [
                            {'kind': kind, 'path': name, 'exposure': exposure}
                            for (kind, name, exposure) in (
                                ('d', 'tools', 'source'),
                                ('f', 'new-source.py', 'source'),
                                ('d', '.pytest_cache', 'source'),
                                ('l', 'linked.py', 'source'),
                                ('d', '.work', 'source'),
                                ('d', '.aws', 'metadata'),
                                ('d', 'secrets', 'metadata'),
                                ('d', '.idea', 'metadata'),
                            )
                        ]
                    }
                )
            )

            findings = root_entry_visibility_findings(manifest, root)

            self.assertEqual(5, len(findings))

            for (name, reason) in (
                ('new-source.py', 'invisible'),
                ('.pytest_cache', 'invisible'),
                ('linked.py', 'not a regular file or directory'),
                ('.work', 'invisible'),
                ('stale.txt', 'absent from host inventory'),
            ):
                self.assertTrue(any(((name in finding) and (reason in finding)) for finding in findings), findings)

    def test_root_visibility_rejects_malformed_duplicate_and_mismatched_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / 'public'

            root.mkdir()
            manifest = pathlib.Path(directory) / 'entries.json'

            for payload in (
                'not JSON',
                json.dumps({'entries': [
                    {'kind': 'f', 'path': name, 'exposure': 'source'}
                    for name in ['../escape']
                ]}),
                json.dumps(
                    {'entries': [
                        {'kind': 'f', 'path': name, 'exposure': 'source'}
                        for name in ['name', 'name']
                    ]}
                ),
                json.dumps({'entries': [{'kind': 'f', 'path': '', 'exposure': 'source'}]}),
            ):
                manifest.write_text(payload)

                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    root_entry_visibility_findings(manifest, root)

            (root / "file").write_text("fixture")

            manifest.write_text(json.dumps({'entries': [{'kind': 'd', 'path': 'file', 'exposure': 'source'}]}))
            findings = root_entry_visibility_findings(manifest, root)

            self.assertEqual(1, len(findings))
            self.assertIn('type disagrees', findings[0])
            manifest.write_text(json.dumps({'entries': [{'kind': 'f', 'path': 'file', 'exposure': 'metadata'}]}))
            self.assertIn('metadata-only', root_entry_visibility_findings(manifest, root)[0])

    def test_discovery_is_recursive_and_inventory_delta_is_directional(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            (root / "compose" / "nested").mkdir(parents=True)
            (root / "compose" / "base.yml").write_text("services: {}\n")
            (root / "compose" / "nested" / "debug.yaml").write_text("services: {}\n")

            discovered = discover_source_files(root=root, subtree="compose")

        self.assertEqual(
            (
                "compose/base.yml",
                "compose/nested/debug.yaml",
            ),
            discovered,
        )

        self.assertEqual(
            (
                ("compose/missing.yml",),
                ("compose/nested/debug.yaml",),
            ),
            inventory_delta(
                discovered=discovered,
                reviewed=("compose/base.yml", "compose/missing.yml"),
            ),
        )

    def test_exact_inventory_names_missing_and_unclassified_files(self) -> None:
        with self.assertRaisesRegex(
            SourceInventoryError,
            re.escape(
                "compose source inventory is not exact; missing=['compose/missing.yml']; unclassified=['compose/new.yml']"
            ),
        ):
            require_exact_inventory(
                label="compose source",
                discovered=("compose/base.yml", "compose/new.yml"),
                reviewed=("compose/base.yml", "compose/missing.yml"),
            )

    def test_discovery_rejects_file_and_directory_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            compose = root / "compose"

            compose.mkdir()
            target = root / "target.yml"

            target.write_text("services: {}\n")
            (compose / "linked.yml").symlink_to(target)

            with self.assertRaises(SourceInventoryError) as caught:
                discover_source_files(root=root, subtree="compose")

            self.assertIn("compose/linked.yml", str(caught.exception))
            self.assertIn("must not be a symlink", str(caught.exception))

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            compose = root / "compose"

            compose.mkdir()
            target = root / "target"

            target.mkdir()
            (compose / "linked").symlink_to(target, target_is_directory=True)

            with self.assertRaises(SourceInventoryError) as caught:
                discover_source_files(root=root, subtree="compose")

            self.assertIn("compose/linked", str(caught.exception))
            self.assertIn("must not be a symlink", str(caught.exception))

    def test_discovery_rejects_invalid_or_missing_source_roots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            for subtree in ("", "/compose", "compose/", "compose/../other"):
                with self.subTest(subtree=subtree), self.assertRaises((TypeError, ValueError)):
                    discover_source_files(root=root, subtree=subtree)

            with self.assertRaisesRegex(
                SourceInventoryError,
                "compose source root must be a directory",
            ):
                discover_source_files(root=root, subtree="compose")


class SourceInventoryRepositoryTests(unittest.TestCase):
    def test_host_root_inventory_is_complete_and_visible_to_source_checks(self):
        self.assertTrue(
            SOURCE_TREE_MANIFEST.is_file(),
            msg="repository checks require a read-only host root-entry inventory"
        )

        for private_name in PRIVATE_ROOT_ENTRIES:
            private_checkout_root = ROOT / private_name

            self.assertFalse(
                private_checkout_root.exists(),
                msg=f"{private_checkout_root=} must stay outside the checker"
            )

        findings = root_entry_visibility_findings(SOURCE_TREE_MANIFEST, ROOT)

        self.assertEqual([], findings, msg="\n".join(findings))

    def test_authored_python_roots_are_complete_safe_trees(self):
        for subtree in ("host", "tools", "tests"):
            with self.subTest(subtree=subtree):
                self.assertTrue(discover_source_files(root=ROOT, subtree=subtree))

    def test_repository_checker_grants_complete_read_only_source_trees(self):
        completed_process = subprocess.run(
            [
                "env",
                f"HUB_RELEASE_ROOT={ROOT / 'host'}",
                "NMR_SELECTED_DOCKER_ENDPOINT=unix:///var/run/docker.sock",
                "DOCKER_CONTEXT_INPUT_ORIGIN=command line",
                "DOCKER_CONTEXT_INPUT=default",
                "bash",
                str(ROOT / "tests/repository/run.sh"),
                "--print",
                "tests/repository",
            ],
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        arguments = shlex.split(completed_process.stdout)

        mounts = [
            arguments[index + 1]
            for (index, command_argument) in enumerate(arguments)
            if command_argument == "--mount"
        ]

        for subtree in ("host", "tools", "tests", "requirements", "containers", "notes"):
            self.assertIn(f"type=bind,src={ROOT / subtree},dst=/workspace/{subtree},readonly", mounts)

        for name in ("Makefile", "README.md"):
            self.assertIn(f"type=bind,src={ROOT / name},dst=/workspace/{name},readonly", mounts)

        self.assertFalse(any((f"src={ROOT / 'secrets'}" in mount) for mount in mounts))
        self.assertFalse(any((f"src={ROOT / 'release-artifacts'}" in mount) for mount in mounts))
        self.assertFalse(any((f"src={ROOT / 'tmp'}" in mount) for mount in mounts))
        self.assertNotIn(f"type=bind,src={ROOT / '.git'},dst=/workspace/.git,readonly", mounts)

        for mount in mounts:
            self.assertNotIn("docker.sock", mount)
            self.assertTrue(mount.endswith(",readonly"), msg=mount)
