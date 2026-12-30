"""Configuration capture follows the selected service's declared host grant."""

from tools.container_guard import require_container

require_container()

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch

from hub.deployment import capacity_projection_request, read_service_file, resolve_service_file


class ServiceFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / 'provider.toml'

        self.source.write_bytes(b'[logging]\n'
            b'level="INFO"\n')

        self.rendered = {
            'services': {'provider': {'configs': [{'source': 'selected', 'target': '/config/provider.toml'}]}},
            'configs': {'selected': {'file': str(self.source)}},
        }

    def bind_directory(self):
        service = self.rendered['services']['provider']
        service['configs'] = []

        service['volumes'] = [
            {
                'type': 'bind',
                'source': str(self.directory),
                'target': '/config',
                'read_only': True,
                'bind': {'create_host_path': False},
            }
        ]

    def test_file_and_directory_grants_resolve_the_same_selected_bytes(self):
        for directory in (False, True):
            with self.subTest(directory=directory):
                if directory:
                    self.bind_directory()

                self.assertEqual(self.source, resolve_service_file(self.rendered, 'provider', '/config/provider.toml'))

                self.assertEqual(
                    self.source.read_bytes(),
                    read_service_file(
                        self.rendered,
                        'provider',
                        '/config/provider.toml',
                        maximum_bytes=65536,
                    ),
                )

    def test_resolution_is_pure_and_does_not_follow_or_inspect_host_paths(self):
        self.bind_directory()

        with (
            patch('hub.deployment.os.open', side_effect=AssertionError('Resolver must not open files')),
            patch.object(Path, 'resolve', side_effect=AssertionError('Resolver must not follow host links')),
            patch.object(Path, 'stat', side_effect=AssertionError('Resolver must not inspect files')),
        ):
            self.assertEqual(self.source, resolve_service_file(self.rendered, 'provider', '/config/provider.toml'))

    def test_atomic_replacement_changes_later_captures_without_mutating_earlier_bytes(self):
        self.bind_directory()
        original = read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)
        replacement = self.directory / 'replacement.toml'

        replacement.write_bytes(b'[logging]\n'
            b'level="ERROR"\n')

        replacement.replace(self.source)

        self.assertEqual(b'[logging]\n'
            b'level="INFO"\n',
            original)

        self.assertEqual(
            replacement_contents := b'[logging]\n'
                b'level="ERROR"\n',
            read_service_file(
                self.rendered,
                'provider',
                '/config/provider.toml',
                maximum_bytes=65536,
            ),
        )

        self.assertEqual(replacement_contents, self.source.read_bytes())

    def test_missing_ambiguous_or_overlaid_grants_refuse_with_role_and_container_path(self):
        candidates = []
        missing = copy.deepcopy(self.rendered)
        missing['services']['provider']['configs'] = []

        candidates.append(missing)
        self.bind_directory()
        ambiguous = copy.deepcopy(self.rendered)
        ambiguous['services']['provider']['configs'] = [{'source': 'selected', 'target': '/config/provider.toml'}]

        candidates.append(ambiguous)

        for kind in ('volume', 'tmpfs'):
            overlay = copy.deepcopy(self.rendered)

            overlay['services']['provider']['volumes'].append({'type': kind, 'target': '/config/provider.toml'})
            candidates.append(overlay)

        temporary = copy.deepcopy(self.rendered)
        temporary['services']['provider']['tmpfs'] = ['/config:rw,size=1m']

        candidates.append(temporary)
        secret = copy.deepcopy(self.rendered)
        secret['services']['provider']['secrets'] = [{'source': 'private', 'target': '/config/provider.toml'}]

        candidates.append(secret)
        writable = copy.deepcopy(self.rendered)
        writable['services']['provider']['volumes'][0]['read_only'] = False

        candidates.append(writable)

        for rendered in candidates:
            with self.subTest(rendered=rendered):
                with self.assertRaisesRegex(ValueError, "role='provider'.*container_path='/config/provider.toml'"):
                    resolve_service_file(rendered, 'provider', '/config/provider.toml')

    def test_invalid_configuration_sources_identify_the_grant_without_printing_host_paths(self) -> None:
        """An ordinary container path is useful when the host source is private."""
        self.rendered['configs']['selected']['file'] = '/private-checkout/../provider.toml'

        with self.assertRaises(ValueError) as source_error:
            resolve_service_file(self.rendered, 'provider', '/config/provider.toml')

        self.assertIn("role='provider'", str(source_error.exception))
        self.assertIn('configuration source', str(source_error.exception))
        self.assertNotIn('private-checkout', str(source_error.exception))

    def test_noncanonical_and_malformed_paths_or_grants_are_not_interpreted(self):
        for path in (
            'relative',
            '/config/../provider.toml',
            '/config/./provider.toml',
            '//config/provider.toml',
            '/config/\n'
            'file',
            '/config\\file',
        ):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    resolve_service_file(self.rendered, 'provider', path)

        self.rendered['configs']['selected'] = {'external': True}

        with self.assertRaises(ValueError):
            resolve_service_file(self.rendered, 'provider', '/config/provider.toml')

    def test_unrelated_runtime_grants_and_configuration_metadata_do_not_change_mapping(self):
        provider = self.rendered['services']['provider']

        provider['configs'][0].update(uid='65532', gid='65532', mode=0o444)
        provider['volumes'] = [{'type': 'volume', 'source': 'session', 'target': '/run', 'read_only': False}]
        provider['tmpfs'] = ['/tmp:rw,size=16m']

        self.assertEqual(self.source, resolve_service_file(self.rendered, 'provider', '/config/provider.toml'))

    def test_capture_refuses_symlink_oversize_and_invalid_bound(self):
        original = self.directory / 'original.toml'

        self.source.rename(original)
        self.source.symlink_to(original)

        with self.assertRaisesRegex(ValueError, 'could not be read and closed'):
            read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)

        self.source.unlink()
        self.source.write_bytes(b'x' * 17)

        with self.assertRaisesRegex(ValueError, 'source_size_bytes=17 exceeds maximum_bytes=16'):
            read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=16)

        for bound in (0, -1, True, 1.5):
            with self.subTest(bound=bound):
                with self.assertRaises(ValueError) as refusal:
                    read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=bound)

                self.assertIn('maximum_bytes', str(refusal.exception))

    def test_changed_source_reports_observed_sizes_without_copying_contents(self) -> None:
        """A real truncate between fstat and read leaves no accepted capture."""
        private_contents = b'PRIVATE-CONFIGURATION-CANARY'

        self.source.write_bytes(private_contents)
        original_fstat = os.fstat

        def truncate_after_metadata(descriptor):
            metadata = original_fstat(descriptor)

            self.source.write_bytes(b'')

            return metadata

        with patch('hub.deployment.os.fstat', side_effect=truncate_after_metadata):
            with self.assertRaises(ValueError) as refusal:
                read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)

        self.assertIn('captured_size_bytes=0', str(refusal.exception))
        self.assertIn(f'source_size_bytes={len(private_contents)}', str(refusal.exception))
        self.assertIn('maximum_bytes=65536', str(refusal.exception))
        self.assertNotIn(private_contents.decode(), str(refusal.exception))

    def test_fifo_refusal_is_bounded_in_a_separate_caller(self):
        self.source.unlink()
        os.mkfifo(self.source)

        program = '''import json,sys
from hub.deployment import read_service_file
try:
    read_service_file(json.loads(sys.argv[1]), 'provider', '/config/provider.toml', maximum_bytes=65536)
except ValueError as failure:
    print(str(failure))
    raise SystemExit(2)
'''

        caller = subprocess.run(
            [sys.executable, '-B', '-c', program, json.dumps(self.rendered)],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertEqual(2, caller.returncode, caller.stderr)
        self.assertIn('not a regular file', caller.stdout)
        self.assertIn("role='provider'", caller.stdout)

    def test_directory_suffix_symlink_cannot_read_outside_the_declared_bind(self):
        self.bind_directory()
        nested = self.directory / 'nested'

        nested.mkdir()
        (nested / 'provider.toml').write_bytes(b'within the declared bind')

        self.assertEqual(
            b'within the declared bind',
            read_service_file(
                self.rendered,
                'provider',
                '/config/nested/provider.toml',
                maximum_bytes=65536,
            ),
        )

        (nested / 'provider.toml').unlink()
        nested.rmdir()
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))

        (outside / 'provider.toml').write_bytes(b'UNGRANTED-HOST-CONFIGURATION-CANARY')
        (self.directory / 'nested').symlink_to(outside, target_is_directory=True)

        program = '''import json,sys
from hub.deployment import read_service_file
try:
    captured = read_service_file(json.loads(sys.argv[1]), 'provider', '/config/nested/provider.toml', maximum_bytes=65536)
except ValueError as failure:
    print(str(failure))
    raise SystemExit(2)
print(captured)
'''

        caller = subprocess.run(
            [sys.executable, '-B', '-c', program, json.dumps(self.rendered)],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertEqual(2, caller.returncode, caller.stderr)
        self.assertIn("role='provider'", caller.stdout)
        self.assertIn("container_path='/config/nested/provider.toml'", caller.stdout)
        self.assertNotIn('UNGRANTED-HOST-CONFIGURATION-CANARY', caller.stdout + caller.stderr)

    def test_missing_source_preserves_the_error_without_disclosing_the_host_path(self) -> None:
        """The planner prints chained failures when it cannot read the selected configuration."""
        self.source.unlink()

        with self.assertRaises(ValueError) as capture_error:
            read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)

        rendered_traceback = ''.join(traceback.format_exception(capture_error.exception))

        self.assertIn('FileNotFoundError', rendered_traceback)
        self.assertIn('/config/provider.toml', rendered_traceback)
        self.assertNotIn(str(self.directory), rendered_traceback)

    def test_read_and_close_failures_preserve_original_causes(self):
        denied = PermissionError('Fixture source open refused')

        with patch('hub.deployment.os.open', side_effect=denied):
            with self.assertRaises(ValueError) as failed:
                read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)

        self.assertIs(denied, failed.exception.__cause__)

        close_failure = OSError('Fixture configuration close failed')
        original_fdopen = os.fdopen

        class FailedClose:
            def __init__(self, descriptor, mode):
                self.stream = original_fdopen(descriptor, mode)

            def __enter__(self):
                return self.stream

            def __exit__(self, *_failure):
                self.stream.close()
                raise close_failure

        with patch('hub.deployment.os.fdopen', side_effect=FailedClose):
            with self.assertRaises(ValueError) as failed:
                read_service_file(self.rendered, 'provider', '/config/provider.toml', maximum_bytes=65536)

        self.assertIs(close_failure, failed.exception.__cause__)

    def test_launcher_refusals_locate_the_option_without_copying_argument_values(self) -> None:
        """Launcher-owned flags stay separate from the scientific child argv."""
        secret = 'PRIVATE-LAUNCHER-CANARY'
        provider = self.rendered['services']['provider']
        provider['image'] = 'fixture:local'

        for (command, expected_fact) in (
            (secret, 'type(launcher_arguments)'),
            ([{secret: secret}], 'argument_index=0'),
            (['--config', secret, '--config', secret], 'option_positions=[0, 2]'),
            (['--', '--config', secret], 'option_positions=[]'),
            (['--config'], 'launcher_argument_count=1'),
            (['--config='], 'launcher_argument_count=1'),
            ([f'--config={secret}', '--config', secret], 'option_positions=[0, 1]'),
        ):
            with self.subTest(expected_fact=expected_fact):
                provider['command'] = command

                with self.assertRaises(ValueError) as refusal:
                    capacity_projection_request(self.rendered)

                self.assertIn("option='--config'", str(refusal.exception))
                self.assertIn(expected_fact, str(refusal.exception))
                self.assertNotIn(secret, str(refusal.exception))

        provider['command'] = ['--config', '/config/provider.toml', '--', '--config', secret]
        (image, request) = capacity_projection_request(self.rendered)

        self.assertEqual('fixture:local', image)
        self.assertEqual(self.source.read_text(), json.loads(request)['configuration'])
