"""Prove the shared capture's private-file boundary with real local Git."""

import pathlib
import stat
import sys
import tempfile
import unittest

ROOT = pathlib.Path(sys.argv.pop(1)).resolve(strict=True)

sys.path.insert(0, str(ROOT / 'packages/acquisition'))

from acquisition_tool.context import materialize_checkout, source_git


class SourceCaptureTests(unittest.TestCase):
    """Exercise capture directly without a second source projector or census."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary.cleanup)
        self.base = pathlib.Path(self.temporary.name)
        self.root = self.base / 'checkout'
        self.capture = self.base / 'capture'

        self.root.mkdir()
        source_git(self.root, 'init', '--quiet')
        source_git(self.root, 'config', 'user.name', 'Capture fixture')
        source_git(self.root, 'config', 'user.email', 'capture@example.invalid')

    def commit(self):
        source_git(self.root, 'add', '.')
        source_git(self.root, 'commit', '--quiet', '-m', 'Capture fixture')

    def test_public_source_survives_while_private_and_ignored_bodies_stay_out(self):
        authored = {
            '.gitignore': '__pycache__/\n',
            'config/delivery.toml.example': 'endpoint = "https://example.invalid"\n',
            'examples/demo/config/deployments/example.toml': 'public = true\n',
            'models/demo/provider/secrets/settings.toml.example': 'public = true\n',
        }

        for (relative_path, content) in authored.items():
            path = self.root / relative_path

            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        self.commit()

        excluded = (
            'host/.aws/credentials',
            'config/deployments/private.toml',
            'weights/model',
            'tmp/data',
            'release-artifacts/data',
            '.idea/workspace.xml',
            'host/__pycache__/module.pyc',
        )

        for relative_path in excluded:
            path = self.root / relative_path

            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('private fixture')

        materialize_checkout(repository_root=self.root, capture_directory=self.capture)

        for (relative_path, content) in authored.items():
            self.assertEqual(content, (self.capture / relative_path).read_text())

            self.assertEqual(
                stat.S_IMODE((self.root / relative_path).stat().st_mode),
                stat.S_IMODE((self.capture / relative_path).stat().st_mode),
            )

        for relative_path in excluded:
            self.assertFalse((self.capture / relative_path).exists(), msg=f'{relative_path=}')

    def test_tracked_private_data_is_rejected_before_any_capture(self):
        private = self.root / 'host/.aws/credentials'

        private.parent.mkdir(parents=True)
        private.write_text('private fixture')
        self.commit()

        with self.assertRaisesRegex(ValueError, 'Tracked private input'):
            materialize_checkout(repository_root=self.root, capture_directory=self.capture)

        self.assertFalse(self.capture.exists())


if __name__ == '__main__':
    unittest.main()
