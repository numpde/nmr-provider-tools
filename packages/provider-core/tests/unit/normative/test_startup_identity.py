"""Deployment identity observes admitted bytes, not paths or a TOML backend."""

from contextlib import redirect_stderr
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from provider_core.startup_identity import observe


class StartupIdentityTests(unittest.TestCase):
    def test_configuration_capture_is_reused_when_its_parent_directory_is_granted(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            configuration = root / 'settings.toml'

            configuration.write_text('[service]\n'
                'limit=1\n')

            with patch('os.open', wraps=os.open) as opened:
                identity = observe([str(root), str(configuration)], config_source=str(configuration))

            self.assertEqual('observed', identity['status'])

            selected_reads = [
                call
                for call in opened.call_args_list
                if call.args[0] in (configuration, str(configuration), 'settings.toml')
            ]

            self.assertEqual(1, len(selected_reads))

    def test_backend_revision_changes_without_a_bootstrap_format_or_file_read(self) -> None:
        configuration = '/selected/future-backend'

        with patch(
            'provider_core.configuration.ConfigurationSnapshot.load',
            return_value=SimpleNamespace(revision_bytes=b'first-db-revision'),
        ) as capture:
            first = observe([configuration], config_source=configuration)

        capture.assert_called_once_with(Path(configuration))

        with patch(
            'provider_core.configuration.ConfigurationSnapshot.load',
            return_value=SimpleNamespace(revision_bytes=b'next-db-revision'),
        ):
            second = observe([configuration], config_source=configuration)

        self.assertNotEqual(first['sha256'], second['sha256'])

    def test_atomic_credential_rotation_at_the_same_path_changes_identity(self) -> None:
        with TemporaryDirectory() as directory:
            credential = Path(directory) / 'credential.json'

            credential.write_bytes(b'private-first-credential')
            first = observe([str(credential)])
            replacement = credential.with_suffix('.replacement')

            replacement.write_bytes(b'private-next-credential')
            replacement.replace(credential)
            second = observe([str(credential)])

            self.assertNotEqual(first['sha256'], second['sha256'])
            self.assertNotIn('private-', repr(first) + repr(second))

    def test_symlink_or_bounded_inventory_refusal_never_supplies_a_convergence_token(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            secret = root / 'secret'

            secret.write_bytes(b'private-startup-identity-canary')
            link = root / 'link'

            link.symlink_to(secret)
            diagnostic = io.StringIO()

            with redirect_stderr(diagnostic):
                linked = observe([str(link)])

                with patch('provider_core.startup_identity.MAX_BOOTSTRAP_BYTES', 1):
                    oversized = observe([str(secret)])

            for identity in (linked, oversized):
                self.assertEqual('unavailable', identity['status'])
                self.assertNotIn('sha256', identity)

            self.assertNotIn('private-startup-identity-canary', diagnostic.getvalue())


if __name__ == '__main__':
    unittest.main()
