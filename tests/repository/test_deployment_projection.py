"""A configuration probe preserves declared grants without runtime mounts."""

from tools.container_guard import require_container

require_container()

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from hub.deployment import capacity_probe, compose_argv, configuration_probe, service_probe, write_argv


class ArgvPlanTests(unittest.TestCase):
    """Select one deployment and retain its exact literal arguments."""

    def test_compose_orders_only_the_selected_layers(self) -> None:
        """Keep the base before deployment overrides and the provider policy last."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='root with spaces ')))
        selected = root / 'deployments' / 'local_1'

        selected.mkdir(parents=True)

        inference = root / 'compose/inference.yaml'
        provider = root / 'compose/provider.yaml'
        layout = selected / 'compose.yaml'
        policy = selected / 'provider.yaml'

        for files in ((inference, layout), (provider, layout, policy), (inference, layout, provider, policy)):
            with self.subTest(files=files):
                arguments = compose_argv(root, selected.name, inference=(inference in files), provider=(provider in files))

                self.assertEqual(['compose', '--project-directory', str(root), '--env-file', '/dev/null'], arguments[:5])
                self.assertEqual(['-f'] * len(files), arguments[5::2])
                self.assertEqual(list(map(str, files)), arguments[6::2])

        for name in ('', '../deployments/local_1', 'missing', 'Local', 'local_1/'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'deployment'):
                compose_argv(root, name, inference=True, provider=True)

        with self.assertRaisesRegex(ValueError, 'layer'):
            compose_argv(root, selected.name, inference=False, provider=False)

    def test_bad_arguments_identify_the_plan_and_position_without_echoing_values(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        secret = 'PRIVATE-ARGUMENT-CANARY'

        for (case_index, argument) in enumerate(({secret: secret}, secret + '\0')):
            with self.subTest(case_index=case_index):
                destination = directory / str(case_index) / 'probe.argv'

                with self.assertRaises(ValueError) as refusal:
                    write_argv(destination, ['literal', argument])

                self.assertIn('argv_path=', str(refusal.exception))
                self.assertIn(str(destination), str(refusal.exception))
                self.assertIn('argument_index=1', str(refusal.exception))
                self.assertNotIn(secret, str(refusal.exception))
                self.assertFalse(destination.parent.exists())

                destination.parent.mkdir()
                destination.write_bytes(b'original')

                with self.assertRaises(ValueError):
                    write_argv(destination, ['literal', argument])

                self.assertEqual(b'original', destination.read_bytes())

    def test_empty_and_literal_arguments_keep_private_nul_separated_encoding(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        destination = directory / 'probe.argv'
        arguments = ['', 'literal $$ $() quote', 'snow 雪']

        write_argv(destination, arguments)

        self.assertEqual(b'\0literal $$ $() quote\0snow \xe9\x9b\xaa\0', destination.read_bytes())
        self.assertEqual(0o600, destination.stat().st_mode & 0o777)

        with self.assertRaises(FileExistsError):
            write_argv(destination, ['replacement'])


class CapacityProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()

        self.addCleanup(self.temporary.cleanup)
        self.capture_directory = Path(self.temporary.name)

    def arguments(self, probe_prefix: Path, artifact_suffix: str) -> list[str]:
        argument_bytes = probe_prefix.with_suffix(artifact_suffix).read_bytes()

        return argument_bytes.decode().removesuffix('\0').split('\0') if argument_bytes else []

    def test_distinct_application_requests_share_one_literal_transport(self) -> None:
        for (application_index, (request_bytes, application)) in enumerate(
            (
                (b'"[uploads]\\nretained_bytes = 4096\\n"', ['-m', 'first', '$()']),
                (b'{"configuration":"opaque","environment":{"MODE":"mock"}}', ['-m', 'second', '雪']),
            )
        ):
            with self.subTest(application_index=application_index):
                probe_prefix = self.capture_directory / f'private,probe-{application_index}'
                image_reference = f'qualified-{application_index}:local'

                capacity_probe(probe_prefix, (image_reference, request_bytes), application)
                self.assertEqual(request_bytes, probe_prefix.with_suffix('.json').read_bytes())
                self.assertEqual([image_reference], self.arguments(probe_prefix, '.image'))
                self.assertEqual(['--stdin'], self.arguments(probe_prefix, '.options'))
                self.assertEqual([], self.arguments(probe_prefix, '.volumes'))

                self.assertEqual(['-B', *application, '/dev/stdin'], self.arguments(probe_prefix, '.application'))

                self.assertEqual(
                    [
                        '--read-only',
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--pids-limit',
                        '32',
                        '--cpus',
                        '1',
                        '--memory',
                        '256m',
                        '--tmpfs',
                        '/tmp:rw,nosuid,nodev,noexec,size=16m',
                        '--env',
                        'PROVIDER_CORE_IN_CONTAINER=1',
                        '--env',
                        'PYTHONDONTWRITEBYTECODE=1',
                        '--env',
                        'OPENBLAS_NUM_THREADS=1',
                        '--env',
                        'OMP_NUM_THREADS=1',
                        '--env',
                        'MKL_NUM_THREADS=1',
                        '--entrypoint',
                        'python',
                    ],
                    self.arguments(probe_prefix, '.grants'),
                )

    def test_request_is_private_even_with_an_unrestricted_caller_umask(self) -> None:
        probe_prefix = self.capture_directory / 'private'

        capture_result = subprocess.run(
            [
                sys.executable,
                '-B',
                '-c',
                'import os, sys; from hub.deployment import capacity_probe; '
                'os.umask(0); capacity_probe(sys.argv[1], ("image", b"private"), ["-m", "probe"])',
                str(probe_prefix),
            ],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, capture_result.returncode, msg=capture_result.stderr)
        self.assertEqual(0o600, probe_prefix.with_suffix('.json').stat().st_mode & 0o777)

    def test_no_source_declaration_cannot_form_a_runnable_probe(self) -> None:
        probe_prefix = self.capture_directory / 'no-source'

        capacity_probe(probe_prefix, None, ['-m', 'must-not-run'])
        self.assertEqual([], self.arguments(probe_prefix, '.image'))
        self.assertEqual([], self.arguments(probe_prefix, '.volumes'))

        self.assertEqual(
            {'no-source.image', 'no-source.volumes'},
            {
                artifact_path.name
                for artifact_path in self.capture_directory.iterdir()
            },
        )

    def test_existing_request_or_symlink_cannot_be_overwritten_or_publish_an_image(self) -> None:
        original_request = self.capture_directory / 'original'

        original_request.write_bytes(b'original request')

        for linked_request in (False, True):
            with self.subTest(linked_request=linked_request):
                probe_prefix = self.capture_directory / f'collision-{linked_request}'
                request_path = probe_prefix.with_suffix('.json')

                if linked_request:
                    request_path.symlink_to(original_request)
                else:
                    request_path.write_bytes(original_request.read_bytes())

                with self.assertRaises(FileExistsError):
                    capacity_probe(probe_prefix, ('image', b'replacement'), ['-m', 'probe'])

                self.assertEqual(b'original request', original_request.read_bytes())
                self.assertEqual(b'original request', request_path.read_bytes())
                self.assertEqual(linked_request, request_path.is_symlink())
                self.assertFalse(probe_prefix.with_suffix('.image').exists())

    def test_existing_image_plan_is_preserved_when_capture_cannot_publish(self) -> None:
        probe_prefix = self.capture_directory / 'existing'

        probe_prefix.with_suffix('.image').write_bytes(b'previous-image\0')

        with self.assertRaises(FileExistsError):
            capacity_probe(probe_prefix, ('replacement', b'new request'), ['-m', 'probe'])

        self.assertEqual(['previous-image'], self.arguments(probe_prefix, '.image'))
        self.assertEqual(b'new request', probe_prefix.with_suffix('.json').read_bytes())
        self.assertFalse(probe_prefix.with_suffix('.application').exists())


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
            ['--check-config', 'literal $$ $() \'quote\''],
            [self.binding],
            **overrides,
        )

    def test_configuration_grants_preserve_security_resources_and_literal_argv(self):
        self.service['command'] = ['--config', '/config/one$$-two$$$$.toml']

        configuration_probe(self.rendered, 'provider', self.image, self.prefix)
        self.assertEqual(['--container-user', '65532:65532'], self.arguments('.options'))
        self.assertEqual([self.image['id']], self.arguments('.image'))
        self.assertEqual(['--config', '/config/one$-two$$.toml', '--check-config'], self.arguments('.application'))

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
                '--annotation',
                'org.systemd.property.MemorySwapMax=uint64 0',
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

        self.capture(entrypoint='python$$', environment_overrides={'SECS_MOCK_INDEX': '1', 'PAIR': '$$$$'})
        self.assertEqual(['--container-user', '1000:1000'], self.arguments('.options'))
        self.assertEqual(['--entrypoint', 'python$$'], self.arguments('.grants')[-2:])
        self.assertIn('SECS_MOCK_INDEX=1', self.arguments('.grants'))
        self.assertNotIn('SECS_MOCK_INDEX=0', self.arguments('.grants'))
        self.assertIn('PAIR=$$$$', self.arguments('.grants'))
        self.assertIn('python$$', self.arguments('.grants'))
        self.assertNotIn('provider_core.runner', self.arguments('.application'))

    def test_selected_entrypoint_tail_is_preserved(self):
        self.service['entrypoint'] = ['python', '-m', 'provider_main']

        self.capture()

        self.assertEqual(
            ['-m', 'provider_main', '--check-config', 'literal $$ $() \'quote\''],
            self.arguments('.application')
        )

    def test_inherited_compose_command_and_environment_decode_dollars_once(self) -> None:
        self.service['entrypoint'] = ['/bin/sh', '-c']
        self.service['command'] = ['printf "%s\\n" "$${VALUE}" "$${PAIR}"; echo $$(printf command)']
        self.service['environment'] = {'VALUE': '$${LITERAL}', 'PAIR': '$$$$', 'KEY$$': '$$$$'}

        service_probe(self.rendered, 'provider', self.image, self.prefix, None, [])

        grants = self.arguments('.grants')

        environment = dict(
            grants[index + 1].split('=', 1)
            for (index, argument) in enumerate(grants)
            if argument == '--env'
        )

        self.assertEqual({'VALUE': '${LITERAL}', 'PAIR': '$$', 'KEY$$': '$$'}, environment)

        completed = subprocess.run(
            ['/bin/sh', *self.arguments('.application')],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )

        self.assertEqual('${LITERAL}\n'
            '$$\n'
            'command\n',
            completed.stdout)

        self.prefix = self.prefix.with_name('entrypoint')

        self.service['entrypoint'] = ['/literal$$', 'argument$$$$']

        self.capture()
        self.assertIn('/literal$', self.arguments('.grants'))
        self.assertEqual('argument$$', self.arguments('.application')[0])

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
        for (case_index, (fields, expected_fact)) in enumerate((
            ({'devices': ['/dev/gpu']}, "unsupported_settings=['devices']"),
            (
                {
                    'deploy': {
                        'resources': {'reservations': {'devices': [{'driver': 'nvidia', 'capabilities': ['gpu']}]}}
                    }
                },
                'include_devices=True',
            ),
            ({'deploy': {'placement': {}, 'resources': {'limits': {'memory': 268435456}}}}, 'include_devices=True'),
            ({'ipc': 'host'}, 'ipc'),
            ({'ipc': 'service:other'}, 'ipc'),
            ({'cgroup': 'host'}, 'cgroup'),
            ({'security_opt': ['seccomp=unconfined']}, 'security_opt'),
            ({'security_opt': ['no-new-privileges', 'apparmor=unconfined']}, 'security_opt'),
            ({'security_opt': ['label=disable']}, 'security_opt'),
            ({'security_opt': ['no-new-privileges:false']}, 'security_opt'),
            ({'privileged': True}, "unsupported_settings=['privileged']"),
            ({'user': 'private-login'}, 'numeric UID:GID'),
            ({'user': 0}, 'numeric UID:GID'),
            ({'environment': {'UNRESOLVED': None}}, "environment_name='UNRESOLVED'"),
        )):
            with self.subTest(fields=fields):
                self.prefix = Path(self.temporary.name) / f'service-{case_index}'

                self.rendered['services']['provider'] = self.service | fields

                with self.assertRaises(ValueError) as refusal:
                    self.capture()

                self.assertIn("role='provider'", str(refusal.exception))
                self.assertIn(expected_fact, str(refusal.exception))
                self.assertNotIn('private-login', str(refusal.exception))
                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_gpu_grant_preserves_devices_without_swarm_scheduling(self) -> None:
        for (case_index, swarm_scheduling) in enumerate(
            ({'placement': {}}, {'placement': {'constraints': ['node.role==worker']}, 'replicas': 3})
        ):
            with self.subTest(scheduling=swarm_scheduling):
                self.prefix = Path(self.temporary.name) / f'gpu-{case_index}'

                self.service['deploy'] = swarm_scheduling | {
                    'resources': {
                        'reservations': {
                            'devices': [
                                {'driver': 'nvidia', 'device_ids': ['12', 'GPU-selected', 'MIG-GPU-selected/1/1'], 'capabilities': ['gpu']},
                            ]
                        }
                    },
                }

                with self.assertRaisesRegex(ValueError, 'include_devices'):
                    self.capture(include_devices='false')

                self.capture(include_devices=True)
                projected_grants = self.arguments('.grants')
                device_option_index = projected_grants.index('--gpus')

                self.assertEqual('"device=12,GPU-selected,MIG-GPU-selected/1/1"', projected_grants[device_option_index + 1])
                self.assertNotIn('--constraint', projected_grants)
                self.assertNotIn('--replicas', projected_grants)

        self.prefix = Path(self.temporary.name) / 'placement-only'

        self.service['deploy'] = {'placement': {}}

        self.capture()
        self.assertNotIn('--gpus', self.arguments('.grants'))

    def test_mounts_must_belong_to_role_and_be_read_only(self):
        for selected in (
            [{'type': 'bind', 'source': '/other', 'target': '/secret', 'read_only': True}],
            [self.service['volumes'][1]],
        ):
            with self.subTest(selected=selected):
                with self.assertRaises(ValueError) as refusal:
                    service_probe(self.rendered, 'provider', self.image, self.prefix, ['--check-config'], selected)

                self.assertIn("service_name='provider'", str(refusal.exception))
                self.assertIn('selected_mount_index=0', str(refusal.exception))
                self.assertNotIn(selected[0]['target'], str(refusal.exception))
                self.assertFalse(self.prefix.with_suffix('.image').exists())

        self.binding['read_only'] = False

        with self.assertRaisesRegex(ValueError, 'read-only'):
            self.capture(readonly_mounts=None)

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

                with self.assertRaises(ValueError) as refusal:
                    service_probe(self.rendered, 'provider', self.image, self.prefix, ['--check-config'], [binding])

                self.assertIn("service_name='provider'", str(refusal.exception))
                self.assertIn('selected_mount_index=0', str(refusal.exception))
                self.assertNotIn(binding['target'], str(refusal.exception))

                if binding['type'] == 'bind':
                    self.assertIn("unsupported_bind_options=['propagation']", str(refusal.exception))
                else:
                    self.assertIn("volume_reference='session'", str(refusal.exception))
                    self.assertIn('volume_external=None', str(refusal.exception))

                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_config_ownership_and_nonfile_definitions_are_not_silently_ignored(self):
        self.service['configs'][0]['uid'] = '1000'

        with self.assertRaises(ValueError) as refusal:
            self.capture()

        self.assertIn("service_name='provider'", str(refusal.exception))
        self.assertIn('configs grant with grant_index=0', str(refusal.exception))
        self.assertNotIn('/config/provider.toml', str(refusal.exception))
        self.assertIn("unsupported_file_options=['uid']", str(refusal.exception))
        del self.service['configs'][0]['uid']
        private_value = 'configuration-value-must-not-appear-in-diagnostics'
        self.rendered['configs']['provider'] = {'environment': private_value}

        with self.assertRaises(ValueError) as refusal:
            self.capture()

        self.assertIn("file_reference='provider'", str(refusal.exception))
        self.assertIn("file_definition_fields=['environment']", str(refusal.exception))
        self.assertNotIn(private_value, str(refusal.exception))
        self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_command_refusals_report_service_and_type_without_argument_values(self) -> None:
        """Malformed command carriers identify their field without copying secrets."""
        private_argument = 'argument-value-must-not-appear-in-diagnostics'

        for (declaration, application, overrides, expected_fact) in (
            ({'command': private_argument}, None, {}, 'command (received str)'),
            ({'command': [private_argument, 1]}, None, {}, 'command (received list)'),
            ({'entrypoint': private_argument}, [], {}, 'entrypoint (received str)'),
            ({}, [], {'entrypoint': [private_argument]}, 'type(entrypoint)'),
            ({}, [], {'entrypoint': ''}, "entrypoint=''"),
        ):
            with self.subTest(expected_fact=expected_fact):
                self.rendered['services']['provider'] = self.service | declaration

                with self.assertRaises(ValueError) as refusal:
                    service_probe(self.rendered, 'provider', self.image, self.prefix, application, [], **overrides)

                self.assertIn("service_name='provider'", str(refusal.exception))
                self.assertIn(expected_fact, str(refusal.exception))
                self.assertNotIn(private_argument, str(refusal.exception))
                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_unsupported_mount_fields_fail_before_nested_options_are_interpreted(self) -> None:
        """Reporting metadata must preserve the original rejection precedence."""

        for mount_kind in ('bind', 'volume'):
            with self.subTest(mount_kind=mount_kind):
                binding = {
                    'type': mount_kind,
                    'source': '/selected',
                    'target': '/checkpoint',
                    'read_only': True,
                    'unexpected': 'private-option-value',
                    mount_kind: None,
                }

                self.service['volumes'].append(binding)

                with self.assertRaises(ValueError) as refusal:
                    service_probe(self.rendered, 'provider', self.image, self.prefix, [], [binding])

                self.assertIn("unsupported_mount_fields=['unexpected']", str(refusal.exception))
                self.assertNotIn('private-option-value', str(refusal.exception))
                self.assertFalse(self.prefix.with_suffix('.image').exists())

    def test_mount_component_refusals_name_the_field_without_copying_path_values(self) -> None:
        """Literal option delimiters fail before any probe plan is written."""
        secret = 'PRIVATE-MOUNT-CANARY'

        for (mount_field, invalid_value, expected_reason) in (
            ('source', None, 'type(mount_path)'),
            ('target', '', 'nonempty path'),
            ('source', secret + ',option', 'comma'),
            ('target', secret + '\0', 'NUL'),
        ):
            with self.subTest(mount_field=mount_field, expected_reason=expected_reason):
                original_binding = dict(self.binding)
                self.binding[mount_field] = invalid_value

                try:
                    with self.assertRaises(ValueError) as refusal:
                        self.capture()

                    self.assertIn(f'{mount_field=}', str(refusal.exception))
                    self.assertIn(expected_reason, str(refusal.exception))
                    self.assertNotIn(secret, str(refusal.exception))
                    self.assertFalse(self.prefix.with_suffix('.image').exists())
                finally:
                    self.binding.clear()
                    self.binding.update(original_binding)

    def test_device_refusals_identify_the_request_without_copying_private_values(self) -> None:
        """A bad later request cannot publish the earlier partial grant vector."""
        secret = 'PRIVATE-DEVICE-CANARY'
        valid_request = {'driver': 'nvidia', 'capabilities': ['gpu'], 'device_ids': ['GPU-selected']}

        for (case_index, (changes, expected_reason)) in enumerate((
            ({'unexpected': secret}, 'device_request_fields='),
            ({'driver': secret}, 'driver must select nvidia'),
            ({'capabilities': [secret]}, 'capabilities must select only gpu'),
            ({'device_ids': '12'}, 'in a list'),
            ({'device_ids': ['all']}, 'explicit GPU'),
            ({'device_ids': ['none']}, 'explicit GPU'),
            ({'device_ids': ['void']}, 'explicit GPU'),
            ({'device_ids': []}, 'device_ids must explicitly select'),
            ({'device_ids': [None]}, 'type(device_identifier)'),
            ({'device_ids': [secret + ',option']}, 'device_identifier_index=0'),
        )):
            with self.subTest(changes=changes):
                self.prefix = Path(self.temporary.name) / f'refused-{case_index}'

                self.service['deploy'] = {
                    'resources': {'reservations': {'devices': [valid_request, valid_request | changes]}},
                }

                with self.assertRaises(ValueError) as refusal:
                    self.capture(include_devices=True)

                self.assertIn("role='provider'", str(refusal.exception))
                self.assertIn('device_request_index=1', str(refusal.exception))
                self.assertIn(expected_reason, str(refusal.exception))
                self.assertNotIn(secret, str(refusal.exception))
                self.assertFalse(self.prefix.with_suffix('.image').exists())
