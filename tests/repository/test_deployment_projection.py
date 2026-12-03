"""A configuration probe preserves declared grants without runtime mounts."""

from tools.container_guard import require_container

require_container()

import copy
from pathlib import Path
import tempfile
import unittest

from host.tools.deployment import service_probe


class ServiceProbeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary.cleanup)
        self.prefix = Path(self.temporary.name) / 'probe'
        self.image = {'id': 'sha256:' + 'a' * 64, 'user': '65532:65532'}

        self.binding = {
            'type': 'bind',
            'source': '/selected/checkpoint',
            'target': '/checkpoint',
            'read_only': True,
            'bind': {'create_host_path': False},
        }

        self.service = {
            'image': 'selected:local',
            'init': True,
            'read_only': True,
            'cap_drop': ['ALL'],
            'security_opt': ['no-new-privileges:true'],
            'pids_limit': 64,
            'cpus': 1,
            'mem_limit': 268435456,
            'memswap_limit': 268435456,
            'shm_size': 1073741824,
            'ipc': 'private',
            'cgroup': 'private',
            'tmpfs': ['/tmp:rw,noexec,size=16m'],
            'group_add': ['1000'],
            'platform': 'linux/amd64',
            'networks': {'interpreter-egress': None},
            'restart': 'unless-stopped',
            'healthcheck': {'test': ['CMD', 'healthcheck']},
            'environment': {'MODEL_MODE': 'cpu', 'SECS_MOCK_INDEX': '0'},
            'volumes': [self.binding, {'type': 'volume', 'source': 'session', 'target': '/run/session'}],
            'configs': [{'source': 'provider', 'target': '/config/provider.toml'}],
            'secrets': [{'source': 'signer', 'target': '/run/credentials/signer'}],
        }

        self.rendered = {
            'services': {'provider': self.service},
            'configs': {'provider': {'file': '/selected/provider.toml'}},
            'secrets': {'signer': {'file': '/selected/signer'}},
            'volumes': {'session': {'name': 'private-session'}},
        }

    def arguments(self, suffix):
        contents = self.prefix.with_suffix(suffix).read_bytes()

        return contents.decode().rstrip('\0').split('\0') if contents else []

    def capture(self, **overrides):
        service_probe(
            self.rendered,
            'provider',
            self.image,
            self.prefix,
            ['--check-config', 'literal $() \'quote\''],
            [self.binding],
            **overrides,
        )

    def test_configuration_grants_preserve_security_resources_and_literal_argv(self):
        self.capture()
        self.assertEqual(['--container-user', '65532:65532'], self.arguments('.options'))
        self.assertEqual([self.image['id']], self.arguments('.image'))
        self.assertEqual(['--check-config', 'literal $() \'quote\''], self.arguments('.application'))

        self.assertEqual(
            [
                '--init',
                '--read-only',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--tmpfs',
                '/tmp:rw,noexec,size=16m',
                '--group-add',
                '1000',
                '--pids-limit',
                '64',
                '--cpus',
                '1',
                '--memory',
                '268435456',
                '--memory-swap',
                '268435456',
                '--shm-size',
                '1073741824',
                '--ipc',
                'private',
                '--cgroupns',
                'private',
                '--platform',
                'linux/amd64',
                '--env',
                'MODEL_MODE=cpu',
                '--env',
                'SECS_MOCK_INDEX=0',
                '--mount',
                'type=bind,src=/selected/checkpoint,dst=/checkpoint,readonly',
                '--mount',
                'type=bind,src=/selected/provider.toml,dst=/config/provider.toml,readonly',
                '--mount',
                'type=bind,src=/selected/signer,dst=/run/credentials/signer,readonly',
            ],
            self.arguments('.grants'),
        )

        self.assertEqual([], self.arguments('.volumes'))
        self.assertEqual(0o600, self.prefix.with_suffix('.grants').stat().st_mode & 0o777)

    def test_explicit_native_entrypoint_and_mock_environment_replace_selected_values(self):
        self.service['entrypoint'] = ['python', '-m', 'provider_core.runner']
        self.service['user'] = '1000:1000'

        self.capture(entrypoint='python', environment_overrides={'SECS_MOCK_INDEX': '1'})
        self.assertEqual(['--container-user', '1000:1000'], self.arguments('.options'))
        self.assertEqual(['--entrypoint', 'python'], self.arguments('.grants')[-2:])
        self.assertIn('SECS_MOCK_INDEX=1', self.arguments('.grants'))
        self.assertNotIn('SECS_MOCK_INDEX=0', self.arguments('.grants'))
        self.assertNotIn('provider_core.runner', self.arguments('.application'))

    def test_selected_entrypoint_tail_is_preserved(self):
        self.service['entrypoint'] = ['python', '-m', 'provider_main']

        self.capture()

        self.assertEqual(
            ['-m', 'provider_main', '--check-config', 'literal $() \'quote\''],
            self.arguments('.application')
        )

    def test_external_checkpoint_is_read_only_without_volume_population(self):
        binding = {'type': 'volume', 'source': 'checkpoint', 'target': '/checkpoint', 'read_only': True}

        self.service['volumes'].append(binding)
        self.rendered['volumes']['checkpoint'] = {'external': True, 'name': 'exact-checkpoint'}

        service_probe(
            self.rendered,
            'provider',
            self.image,
            self.prefix,
            ['-I', '-c', 'check_configuration()'],
            [binding],
            entrypoint='python',
        )

        self.assertEqual(['exact-checkpoint'], self.arguments('.volumes'))

        self.assertIn(
            'type=volume,src=exact-checkpoint,dst=/checkpoint,readonly,volume-nocopy',
            self.arguments('.grants')
        )

        self.assertFalse(any(('private-session' in argument) for argument in self.arguments('.grants')))

    def test_unsupported_or_unresolved_execution_settings_fail_before_probe_files(self):
        for fields in (
            {'devices': ['/dev/gpu']},
            {'deploy': {'resources': {'reservations': {'devices': [{'driver': 'nvidia', 'capabilities': ['gpu']}]}}}},
            {'privileged': True},
            {'user': 'named-user'},
            {'environment': {'UNRESOLVED': None}},
        ):
            with self.subTest(fields=fields):
                original = copy.deepcopy(self.service)

                self.service.update(fields)

                with self.assertRaises(ValueError):
                    self.capture()

                self.assertFalse(self.prefix.with_suffix('.image').exists())
                self.service.clear()
                self.service.update(original)

    def test_mounts_must_belong_to_role_and_be_read_only(self):
        for selected in (
            [{'type': 'bind', 'source': '/other', 'target': '/secret', 'read_only': True}],
            [self.service['volumes'][1]],
        ):
            with self.subTest(selected=selected):
                with self.assertRaises(ValueError):
                    service_probe(self.rendered, 'provider', self.image, self.prefix, ['--check-config'], selected)

                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_nonexternal_volume_and_unrepresented_mount_options_are_refused(self):
        for binding in (
            {'type': 'volume', 'source': 'session', 'target': '/state', 'read_only': True},
            {
                'type': 'bind',
                'source': '/selected',
                'target': '/data',
                'read_only': True,
                'bind': {'propagation': 'shared'},
            },
        ):
            with self.subTest(binding=binding):
                self.service['volumes'].append(binding)

                with self.assertRaises(ValueError):
                    service_probe(self.rendered, 'provider', self.image, self.prefix, ['--check-config'], [binding])

                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_config_ownership_and_nonfile_definitions_are_not_silently_ignored(self):
        self.service['configs'][0]['uid'] = '1000'

        with self.assertRaises(ValueError):
            self.capture()

        del self.service['configs'][0]['uid']
        self.rendered['configs']['provider'] = {'environment': 'CONFIG_TEXT'}

        with self.assertRaises(ValueError):
            self.capture()

        self.assertFalse(self.prefix.with_suffix('.image').exists())
