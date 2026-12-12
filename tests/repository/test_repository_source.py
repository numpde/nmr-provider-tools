"""Source metadata and retained public projection behavior."""

import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

from tools.container_guard import require_container

require_container()

from acquisition_tool import context  # ruffer: ignore[ruff-E402] -- Container admission.
from operations.testing import repository_source  # ruffer: ignore[ruff-E402] -- Container admission.


class RepositorySourceTests(unittest.TestCase):
    """Verify source metadata and immutable projection properties."""

    def test_unattributed_capture_data_cannot_be_exposed_to_the_worker(self) -> None:
        """Generated capture files need source authority before receiving a grant."""
        self._captured_repository()
        self.inputs.joinpath('repository/sitecustomize.py').write_text('unexpected generated input')
        repository_source.collect(root=self.root, run_directory=self.run)

        with self.assertRaisesRegex(ValueError, 'matching public host metadata'):
            repository_source.project(root=self.root, run_directory=self.run)

        self.assertFalse(self.inputs.joinpath('source-mounts.argv').exists())
        self.assertFalse(self.run.joinpath('outputs/source-view.json').exists())

    def test_changed_capture_node_kind_cannot_be_labeled_metadata_only(self) -> None:
        """A mismatched retained source is rejected before publishing any grants."""
        self._captured_repository()
        captured_file = self.inputs / 'repository/host/main.py'

        captured_file.unlink()
        captured_file.mkdir()
        repository_source.collect(root=self.root, run_directory=self.run)

        with self.assertRaisesRegex(ValueError, 'matching public host metadata'):
            repository_source.project(root=self.root, run_directory=self.run)

        self.assertFalse(self.inputs.joinpath('source-tree.json').exists())

    def test_private_umask_produces_readable_view_without_mutating_captured_modes(self) -> None:
        """Mapped workers need read/traverse grants independent of host umask."""
        self._captured_repository()
        captured_file = self.inputs / 'repository/host/main.py'

        captured_file.chmod(0o600)
        self.root.joinpath('host/main.py').chmod(0o600)
        repository_source.collect(root=self.root, run_directory=self.run)

        projected = subprocess.run(
            [
                '/bin/bash',
                '-c',
                'umask 077; exec "$@"',
                'source-umask-fixture',
                sys.executable,
                '-I',
                '-S',
                '-B',
                repository_source.__file__,
                'project',
                str(self.root),
                str(self.run),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

        self.assertEqual(0, projected.returncode, projected.stderr)
        public_root = self.inputs / 'public-source'
        public_file = public_root / 'host/main.py'

        self.assertEqual(0o755, stat.S_IMODE(public_root.stat().st_mode))
        self.assertEqual(0o755, stat.S_IMODE(public_root.joinpath('host').stat().st_mode))
        self.assertEqual(0o644, stat.S_IMODE(public_file.stat().st_mode))
        self.assertEqual(0o600, stat.S_IMODE(captured_file.stat().st_mode))
        self.assertEqual(captured_file.read_bytes(), public_file.read_bytes())
        self.assertNotEqual(captured_file.stat().st_ino, public_file.stat().st_ino)

    def setUp(self) -> None:
        """Create a source tree with public, ignored, private, and linked entries."""
        self.temporary_directory = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary_directory.cleanup)
        self.base = pathlib.Path(self.temporary_directory.name)
        self.root = self.base / 'checkout'
        self.run = self.base / 'run'
        self.inputs = self.run / 'inputs'

        self.root.mkdir()
        self.inputs.mkdir(parents=True)
        (self.root / 'host').mkdir()
        (self.root / 'host' / 'main.py').write_text('captured bytes\n', encoding='utf-8')
        (self.root / 'host' / '__pycache__').mkdir()
        (self.root / 'host' / '__pycache__' / 'main.pyc').write_bytes(b'ignored cache payload')
        (self.root / '.agents').mkdir()
        (self.root / '.agents' / 'private.txt').write_text('private', encoding='utf-8')
        (self.root / 'config').mkdir()
        (self.root / 'config' / 'deployments').mkdir()
        (self.root / 'config' / 'deployments' / 'private.toml').write_text('private', encoding='utf-8')
        (self.root / '.git').mkdir()
        (self.root / '.git' / 'config').write_text('metadata', encoding='utf-8')
        (self.root / 'host' / 'linked.py').symlink_to('main.py')

    def _captured_repository(self) -> pathlib.Path:
        """Build the retained editable-source tree used by projection tests."""
        captured = self.inputs / 'repository'

        captured.mkdir()
        (captured / 'host').mkdir()
        (captured / 'host' / 'main.py').write_text('captured bytes\n', encoding='utf-8')
        (captured / 'host' / 'linked.py').symlink_to('main.py')
        (captured / 'host' / '.git').mkdir()
        (captured / 'host' / '.git' / 'config').write_text('generated metadata', encoding='utf-8')

        return captured

    def test_private_source_policy_covers_roots_components_and_authored_examples(self) -> None:
        """Root-only exclusions coexist with private credential components at any depth."""

        private_paths = (
            '.idea/workspace.xml',
            'release-artifacts/old/run.json',
            'tmp/run/output.txt',
            'config/deployments/host.toml',
            'nested/plugins/.agents/state',
            'nested/plugins/.aws/credentials',
            'nested/plugins/.codex/session',
            'secrets/token',
            'weights/model.bin',
        )

        for relative_path in private_paths:
            with self.subTest(relative_path=relative_path):
                self.assertTrue(context.is_private_source_path(relative_path))

        for relative_path in (
            'examples/demo/config/deployments/cluster.toml',
            'examples/demo/tmp/config.toml',
            'examples/demo/.idea/config.toml',
            'packages/vendor/weights.py',
            'models/demo/provider/secrets/settings.toml.example',
            'models/demo/weights/metadata.py',
        ):
            with self.subTest(relative_path=relative_path):
                self.assertFalse(context.is_private_source_path(relative_path))

    def test_project_copies_captured_bytes_and_preserves_symlink_without_following(self) -> None:
        """Independent single-link files preserve evidence and existing verifier contracts."""
        captured = self._captured_repository()

        repository_source.collect(root=self.root, run_directory=self.run)
        (self.root / 'host' / 'main.py').write_text('live edit after capture\n', encoding='utf-8')

        repository_source.project(root=self.root, run_directory=self.run)

        projected_file = self.inputs / 'public-source' / 'host' / 'main.py'

        self.assertEqual('captured bytes\n', projected_file.read_text(encoding='utf-8'))
        self.assertNotEqual((captured / 'host' / 'main.py').stat().st_ino, projected_file.stat().st_ino)
        self.assertEqual(1, projected_file.stat().st_nlink)
        projected_file.write_text('changed public view\n', encoding='utf-8')
        self.assertEqual('captured bytes\n', (captured / 'host' / 'main.py').read_text(encoding='utf-8'))
        self.assertTrue((self.inputs / 'public-source' / 'host' / 'linked.py').is_symlink())
        self.assertEqual(pathlib.Path('main.py'), (self.inputs / 'public-source' / 'host' / 'linked.py').readlink())
        self.assertFalse((self.inputs / 'public-source' / 'host' / '.git').exists())

    def test_metadata_retains_ignored_and_private_names_without_payload_placeholders(self) -> None:
        """Metadata keeps ignored names while private bodies and fake files stay absent."""
        self._captured_repository()
        repository_source.collect(root=self.root, run_directory=self.run)
        repository_source.project(root=self.root, run_directory=self.run)

        entries = repository_source.read_source_entries(self.inputs / 'source-tree.json')
        indexed = {entry['path']: entry for entry in entries}

        self.assertEqual(
            {'kind': 'f', 'path': 'host/__pycache__/main.pyc', 'exposure': 'metadata'},
            indexed['host/__pycache__/main.pyc'],
        )

        self.assertEqual('source', indexed['host/main.py']['exposure'])
        self.assertEqual('l', indexed['host/linked.py']['kind'])
        self.assertEqual('metadata', indexed['.agents']['exposure'])
        self.assertNotIn('.agents/private.txt', indexed)
        self.assertEqual('metadata', indexed['config/deployments']['exposure'])
        self.assertNotIn('config/deployments/private.toml', indexed)
        self.assertFalse((self.inputs / 'public-source' / 'host' / '__pycache__').exists())
        self.assertFalse((self.inputs / 'public-source' / '.agents').exists())
        self.assertFalse((self.inputs / 'public-source' / 'config' / 'deployments').exists())
        self.assertFalse((self.inputs / 'public-source' / '.git').exists())

    def test_changed_metadata_aborts_before_creating_projection(self) -> None:
        """A changed path inventory prevents creation of a mixed source view."""
        self._captured_repository()
        repository_source.collect(root=self.root, run_directory=self.run)
        (self.root / 'host' / 'new.py').write_text('new path', encoding='utf-8')

        with self.assertRaisesRegex(ValueError, 'names or node kinds changed'):
            repository_source.project(root=self.root, run_directory=self.run)

        self.assertFalse((self.inputs / 'public-source').exists())

    def test_mount_arguments_are_readonly_nul_delimited_pairs(self) -> None:
        """The generated argument file contains explicit read-only bind mounts."""
        self._captured_repository()
        repository_source.collect(root=self.root, run_directory=self.run)
        repository_source.project(root=self.root, run_directory=self.run)

        arguments = (self.inputs / 'source-mounts.argv').read_bytes().split(b'\0')[:-1]

        self.assertEqual(0, len(arguments) % 2)
        self.assertIn(b'--mount', arguments)
        self.assertTrue(any(argument.endswith(b',readonly') for argument in arguments))

    def test_private_root_list_excludes_nested_config_parent(self) -> None:
        """Nested private policy does not hide its public parent directory."""
        self.assertIn('.agents', repository_source.PRIVATE_ROOT_ENTRIES)
        self.assertIn('.git', repository_source.PRIVATE_ROOT_ENTRIES)
        self.assertNotIn('config', repository_source.PRIVATE_ROOT_ENTRIES)


if __name__ == '__main__':
    unittest.main()
