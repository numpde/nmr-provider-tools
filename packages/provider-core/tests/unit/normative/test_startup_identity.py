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
from provider_core.startup_file import StartupFileRejected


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
            return_value=SimpleNamespace(revision_bytes=b'first-db-revision', bootstrap_generation=None),
        ) as capture:
            first = observe([configuration], config_source=configuration)

        capture.assert_called_once_with(Path(configuration))

        with patch(
            'provider_core.configuration.ConfigurationSnapshot.load',
            return_value=SimpleNamespace(revision_bytes=b'next-db-revision', bootstrap_generation=None),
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

    def test_restoring_bytes_cannot_restore_an_old_grant_generation(self) -> None:
        """In-place edits and atomic replacements stay visible after rollback."""

        with TemporaryDirectory() as directory:
            root = Path(directory)

            for is_configuration in (False, True):
                with self.subTest(is_configuration=is_configuration):
                    selected = root / ('settings.toml' if is_configuration else 'credential')

                    original_bytes = (b'[service]\n'
                        b'limit=1\n') if is_configuration else b'original-private-credential'

                    changed_bytes = (b'[service]\n'
                        b'limit=2\n') if is_configuration else b'changed-private-credential'

                    selected.write_bytes(original_bytes)
                    source = str(selected) if is_configuration else None
                    first = observe([str(selected)], config_source=source)

                    self.assertEqual(first, observe([str(selected)], config_source=source))
                    selected.write_bytes(changed_bytes)
                    selected.write_bytes(original_bytes)
                    restored = observe([str(selected)], config_source=source)

                    self.assertNotEqual(first['sha256'], restored['sha256'])
                    replacement = selected.with_suffix('.replacement')

                    replacement.write_bytes(original_bytes)
                    replacement.replace(selected)
                    replaced = observe([str(selected)], config_source=source)

                    self.assertNotEqual(restored['sha256'], replaced['sha256'])
                    self.assertNotIn('private-credential', repr(first) + repr(restored) + repr(replaced))
                    saved = selected.with_suffix('.saved')

                    selected.rename(saved)
                    selected.write_bytes(changed_bytes)
                    saved.replace(selected)
                    returned = observe([str(selected)], config_source=source)

                    self.assertNotEqual(replaced['sha256'], returned['sha256'])

    def test_configuration_read_race_disables_skip_without_publishing_a_token(self) -> None:
        """A source-owner admission refusal remains unavailable optional evidence."""

        with (
            patch(
                'provider_core.configuration.ConfigurationSnapshot.load',
                side_effect=StartupFileRejected('configuration changed during capture'),
            ),
            redirect_stderr(io.StringIO()),
        ):
            identity = observe(['/selected/configuration'], config_source='/selected/configuration')

        self.assertEqual('unavailable', identity['status'])
        self.assertNotIn('sha256', identity)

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
