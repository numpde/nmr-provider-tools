"""Host qualification for captured editable-source privacy boundaries."""

import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest


ROOT = pathlib.Path(sys.argv.pop(1)).resolve(strict=True)

sys.path[:0] = [
    str(ROOT),
    str(ROOT / 'host'),
    str(ROOT / 'packages/acquisition'),
    str(ROOT / 'packages/type-requirements/src'),
]

from acquisition_tool import context  # ruffer: ignore[ruff-E402] -- Explicit host qualification bootstrap.
from operations.testing import repository_source  # ruffer: ignore[ruff-E402] -- Explicit host qualification bootstrap.


class SourceCaptureTests(unittest.TestCase):
    """Exercise real Git capture without requiring Git in the checker image."""

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary_directory.cleanup)
        self.base = pathlib.Path(self.temporary_directory.name)
        self.root = self.base / 'checkout'
        self.run = self.base / 'run'
        self.inputs = self.run / 'inputs'

        self.root.mkdir()
        self.inputs.mkdir(parents=True)

    def _git(self, root: pathlib.Path, *arguments: str) -> None:
        """Run one local Git command in the host-only qualification fixture."""
        context.source_git(root, *arguments)

    def _checkout_with_identity(self) -> None:
        """Initialize the fixture checkout and its local commit identity."""
        self._git(self.root, 'init', '--quiet')
        self._git(self.root, 'config', 'user.name', 'Repository source test')
        self._git(self.root, 'config', 'user.email', 'repository-source@example.invalid')

    def test_capture_and_projection_exclude_private_bodies_and_keep_authored_example(self) -> None:
        """Real capture omits private paths while retaining example config and cache metadata."""
        self._checkout_with_identity()

        (self.root / '.gitignore').write_text('__pycache__/\n'
            'examples/demo/plugins/secrets/token\n',
            encoding='utf-8')

        authored_example = self.root / 'examples/demo/config/deployments/example.toml'

        authored_example.parent.mkdir(parents=True)
        authored_example.write_text('cluster = "example"\n', encoding='utf-8')
        authored_secret_example = self.root / 'models/demo/provider/secrets/settings.toml.example'

        authored_secret_example.parent.mkdir(parents=True)
        authored_secret_example.write_text('endpoint = "https://example.invalid"\n', encoding='utf-8')
        tracked_source = self.root / 'host/main.py'

        tracked_source.parent.mkdir(parents=True)
        tracked_source.write_text('print("source")\n', encoding='utf-8')

        # Model the hub already retained by operation_begin. The snapshot must
        # use its candidate capture owner even while the installed hub is older.
        release_pin = json.loads(os.environ['HUB_RELEASE_PIN'])

        (self.root / 'hub').mkdir()
        (self.root / 'hub/release.json').write_text(json.dumps(release_pin))
        (self.inputs / 'request.json').write_text(json.dumps({'hub': release_pin}))
        captured_suite = self.inputs / 'hub/hub/test_suite.py'

        captured_suite.parent.mkdir(parents=True)
        shutil.copyfile(pathlib.Path(os.environ['HUB_RELEASE_ROOT']) / 'hub/test_suite.py', captured_suite)

        self._git(
            self.root,
            'add',
            '.gitignore',
            'examples/demo/config/deployments/example.toml',
            'models/demo/provider/secrets/settings.toml.example',
            'host/main.py',
        )

        self._git(self.root, 'commit', '--quiet', '-m', 'Add public source')

        private_paths = (
            'host/plugins/.aws/credentials',
            'examples/demo/plugins/.codex/session',
            'examples/demo/plugins/secrets/token',
            '.idea/workspace.xml',
            'release-artifacts/old/run.json',
            'tmp/run/output.txt',
            'config/deployments/private.toml',
        )

        for relative_path in private_paths:
            private_file = self.root / relative_path

            private_file.parent.mkdir(parents=True, exist_ok=True)
            private_file.write_text(f'private canary: {relative_path}\n', encoding='utf-8')

        ignored_bytecode = self.root / 'host/__pycache__/main.pyc'

        ignored_bytecode.parent.mkdir(parents=True)
        ignored_bytecode.write_bytes(b'ignored-bytecode-canary')

        capture = self.inputs / 'repository'

        repository_source.main(['snapshot', str(self.root), str(self.run)])

        for relative_path in private_paths:
            with self.subTest(relative_path=relative_path):
                self.assertFalse((capture / relative_path).exists())

        self.assertFalse((capture / 'host/__pycache__/main.pyc').exists())

        self.assertEqual(
            'cluster = "example"\n',
            (capture / 'examples/demo/config/deployments/example.toml').read_text(encoding='utf-8'),
        )

        public_source = self.inputs / 'public-source'

        for source_view in (capture, public_source):
            self.assertEqual(
                authored_secret_example.read_bytes(),
                (source_view / authored_secret_example.relative_to(self.root)).read_bytes(),
            )

        for relative_path in private_paths:
            with self.subTest(relative_path=relative_path):
                self.assertFalse((public_source / relative_path).exists())

        self.assertEqual(
            'cluster = "example"\n',
            (public_source / 'examples/demo/config/deployments/example.toml').read_text(encoding='utf-8'),
        )

        manifest_entries = repository_source.read_source_entries(self.inputs / 'source-tree.json')
        manifest_by_path = {entry['path']: entry for entry in manifest_entries}

        self.assertEqual('metadata', manifest_by_path['host/__pycache__/main.pyc']['exposure'])

    def test_tracked_nested_private_component_is_rejected_before_capture(self) -> None:
        """Committed private files fail before creating the retained Git capture."""
        self._checkout_with_identity()
        private_file = self.root / 'host/plugins/.aws/credentials'

        private_file.parent.mkdir(parents=True)
        private_file.write_text('tracked-secret-canary\n', encoding='utf-8')
        self._git(self.root, 'add', 'host/plugins/.aws/credentials')
        self._git(self.root, 'commit', '--quiet', '-m', 'Add private fixture')
        capture = self.inputs / 'repository'

        with self.assertRaisesRegex(ValueError, 'Tracked private input'):
            context.materialize_checkout(repository_root=self.root, capture_directory=capture)

        self.assertFalse(capture.exists())


if __name__ == '__main__':
    unittest.main()
