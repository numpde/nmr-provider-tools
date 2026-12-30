"""Deployment shortcuts require current, complete per-service evidence."""

import json
import os
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from hub import deployment_intent, deployment_status  # ruffer: ignore[ruff-E402] -- Container admission.
from hub.work import read_record, write_record  # ruffer: ignore[ruff-E402] -- Container admission.


class DeploymentIntentTests(unittest.TestCase):
    """Check graph-wide invalidation and fail-closed optional identity evidence."""

    def setUp(self) -> None:
        self.run = Path(self.enterContext(tempfile.TemporaryDirectory()))

        (self.run / 'inputs/image-selection').mkdir(parents=True)
        (self.run / 'logs').mkdir()

        self.model = {
            'name': 'fixture',
            'configs': {'provider': {'file': '/private/provider.toml'}},
            'services': {
                'provider': {
                    'image': 'sha256:' + 'a' * 64,
                    'configs': [{'source': 'provider', 'target': '/config.toml'}],
                    'labels': {deployment_intent.STATUS_LABEL: json.dumps({'provider': {'config': '/config.toml'}})},
                },
                'worker': {
                    'image': 'sha256:' + 'b' * 64,
                    'command': ['worker'],
                    'healthcheck': {'test': ['CMD', 'ready']},
                },
            },
        }

        write_record(self.run / 'inputs/rendered.json', self.model)
        write_record(self.run / 'inputs/image-selection/deployment.json', {'services': {}})

        write_record(
            self.run / 'inputs/startup-plan.json',
            {'provider': {'config_source': '/config.toml', 'probe': 'startup-0'}, 'worker': {'config_source': None}},
        )

        write_record(
            self.run / 'inputs/image-facts.json',
            {
                self.model['services']['provider']['image']: {
                    'id': self.model['services']['provider']['image'],
                    'user': '65532:65532',
                }
            },
        )

        self.startup('c' * 64)

    def startup(self, checksum: str) -> None:
        """Supply only the SDK port's opaque observation, never secret bytes."""
        write_record(self.run / 'logs/startup-0.stdout', {'startup': {'status': 'observed', 'sha256': checksum}})

    def observations(self, desired: dict) -> list[dict]:
        """Expose Engine observations independently from desired declarations."""

        return [
            {
                'service': role,
                'project': 'fixture',
                'image': facts['image'],
                'intent': facts['intent'],
                'running': True,
                'status': 'running',
                'health': 'healthy',
                'restart_policy': {'Name': 'no', 'MaximumRetryCount': 0},
            }
            for (role, facts) in desired['services'].items()
        ]

    def test_map_and_list_labels_have_the_same_status_and_deployment_intent(self) -> None:
        """Nested Compose inheritance cannot change the monitoring input contract."""
        self.model['services']['provider']['labels']['example.literal'] = 'a=b'
        self.model['services']['provider']['labels']['example.flag'] = ''

        mapped = deployment_intent.prepare(self.run, self.model)
        labels = self.model['services']['provider']['labels']
        observations = self.observations(mapped)

        for observed in observations:
            observed.update(
                id='fixture-' + observed['service'],
                working_dir=str(self.run),
                status_descriptor=labels[deployment_intent.STATUS_LABEL] if observed['service'] == 'provider' else None,
            )

        expected = None

        for representation in (labels, [(key + '=' + value) for (key, value) in labels.items()]):
            self.model['services']['provider']['labels'] = representation

            self.assertEqual(mapped, deployment_intent.prepare(self.run, self.model))
            directory = self.run / ('map-status' if isinstance(representation, dict) else 'list-status')

            directory.mkdir()
            deployment_status.prepare(self.model, observations, directory, checkout_root=self.run)
            actual = read_record(directory / 'plan.json')

            if expected is None:
                expected = actual
            else:
                self.assertEqual(expected, actual)

        deployment_intent.startup_probes(self.run)

        self.assertEqual(
            '/config.toml',
            read_record(self.run / 'inputs/startup-plan.json')['provider']['config_source']
        )

    def test_provider_bootstrap_change_leaves_worker_intent_stable(self) -> None:
        """Credential rotation invalidates the provider without recreating workers."""
        first = deployment_intent.prepare(self.run, self.model)

        self.assertEqual(first, deployment_intent.prepare(self.run, self.model))
        self.startup('d' * 64)
        changed = deployment_intent.prepare(self.run, self.model)

        self.assertNotEqual(first['services']['provider']['intent'], changed['services']['provider']['intent'])
        self.assertEqual(first['services']['worker'], changed['services']['worker'])

    def test_partial_worker_apply_and_missing_declared_health_cannot_converge(self) -> None:
        """A provider token cannot hide an unchanged worker after partial apply."""
        previous = deployment_intent.prepare(self.run, self.model)
        self.model['services']['worker']['command'] = ['changed-worker']

        current = deployment_intent.prepare(self.run, self.model)
        observed = self.observations(current)

        self.assertTrue(deployment_intent.converged(current, observed))
        observed[1]['intent'] = previous['services']['worker']['intent']

        self.assertFalse(deployment_intent.converged(current, observed))
        observed = self.observations(current)
        observed[1]['health'] = None

        self.assertFalse(deployment_intent.converged(current, observed))

    def test_omitted_restart_still_requires_docker_default_for_every_service(self) -> None:
        """An in-place worker policy edit must block both provider shortcuts."""
        desired = deployment_intent.prepare(self.run, self.model)
        observed = self.observations(desired)
        observed[1]['restart_policy']['Name'] = 'always'

        with self.assertRaisesRegex(RuntimeError, 'worker supervision'):
            deployment_intent.converged(desired, observed)

        observed[0].update(running=False, status='exited', oom_killed=False, exit_code=1)

        with self.assertRaisesRegex(RuntimeError, 'worker supervision'):
            deployment_intent.converged(desired, observed, resume_provider=True)

    def test_provider_rotation_must_not_mask_supervision_drift_in_a_reused_worker(self) -> None:
        """A changed provider token can leave an unchanged worker in place."""
        desired = deployment_intent.prepare(self.run, self.model)
        observed = self.observations(desired)
        observed[0]['intent'] = 'old-provider'
        observed[1]['restart_policy']['Name'] = 'always'

        with self.assertRaisesRegex(RuntimeError, 'worker supervision'):
            deployment_intent.converged(desired, observed)

        observed[1]['intent'] = 'old-worker'
        self.assertFalse(deployment_intent.converged(desired, observed))

        with self.assertRaisesRegex(RuntimeError, 'worker supervision'):
            deployment_intent.require_supervision(desired, observed, applied=True)

    def test_deploy_restart_policy_delegates_to_compose(self) -> None:
        """Do not infer an Engine default when Compose has another policy owner."""
        self.model['services']['worker']['deploy'] = {'restart_policy': {'condition': 'any'}}
        desired = deployment_intent.prepare(self.run, self.model)

        self.assertFalse(deployment_intent.converged(desired, self.observations(desired)))

    def test_zero_swap_follows_the_service_even_without_an_intent_label(self) -> None:
        """A reload must preserve the worker's zero swap without changing its peers."""
        provider, worker = self.model['services'].values()
        provider.update(mem_limit='67108864', memswap_limit='134217728')
        worker.update(mem_limit='67108864', memswap_limit='67108864')
        desired = deployment_intent.prepare(self.run, self.model)
        overrides = read_record(self.run / 'inputs/intent.override.json')['services']
        self.assertNotIn('annotations', overrides['provider'])
        annotation = {'org.systemd.property.MemorySwapMax': 'uint64 0'}
        self.assertEqual(annotation, overrides['worker']['annotations'])
        self.assertIn('labels', overrides['worker'])

        # The differing startup grant must invalidate pre-annotation deployments.
        worker['annotations'] = annotation

        self.assertEqual(desired, deployment_intent.prepare(self.run, self.model))
        del worker['annotations']

        worker['deploy'] = {'restart_policy': {'condition': 'any'}}

        deployment_intent.prepare(self.run, self.model)
        overrides = read_record(self.run / 'inputs/intent.override.json')['services']
        self.assertEqual({'annotations': annotation}, overrides['worker'])

    def test_live_supervision_must_still_match_the_admitted_restart_limit(self) -> None:
        """Docker update leaves image, intent and project labels unchanged."""
        self.model['services']['provider']['restart'] = 'on-failure:3'
        desired = deployment_intent.prepare(self.run, self.model)
        observed = self.observations(desired)
        provider = observed[0]
        policy = {'Name': 'on-failure', 'MaximumRetryCount': 3}
        provider['restart_policy'] = policy

        self.assertTrue(deployment_intent.converged(desired, observed))

        for drift in ({'Name': 'no', 'MaximumRetryCount': 0}, {'Name': 'on-failure', 'MaximumRetryCount': 0}):
            provider['restart_policy'] = drift

            with self.assertRaisesRegex(RuntimeError, 'supervision'):
                deployment_intent.converged(desired, observed)

    def test_unavailable_sdk_identity_disables_shortcut(self) -> None:
        """Bounded or unsupported bootstrap namespaces retain ordinary up behavior."""
        write_record(self.run / 'logs/startup-0.stdout', {'startup': {'status': 'unavailable'}})
        desired = deployment_intent.prepare(self.run, self.model)

        self.assertIsNone(desired['services']['provider']['intent'])
        self.assertFalse(deployment_intent.converged(desired, self.observations(desired)))

    def test_undeclared_worker_file_grants_disable_shortcut(self) -> None:
        """Legacy worker config paths cannot stand in for unobserved file bytes."""
        self.model['services']['worker']['configs'] = [{'source': 'provider', 'target': '/worker.toml'}]

        write_record(self.run / 'inputs/rendered.json', self.model)
        deployment_intent.startup_probes(self.run)
        plan = read_record(self.run / 'inputs/startup-plan.json')

        self.assertEqual('undeclared-sdk', plan['worker']['unavailable'])
        desired = deployment_intent.prepare(self.run, self.model)

        self.assertIsNone(desired['services']['worker']['intent'])
        self.assertIsNone(desired['services']['provider']['intent'])
        self.assertFalse(deployment_intent.converged(desired, self.observations(desired)))

    def test_startup_probe_does_not_copy_application_environment(self) -> None:
        """Identity probes keep their guard marker without duplicating env secrets."""
        self.model['services']['provider']['environment'] = {'PRIVATE_TOKEN': 'private-startup-env-canary'}

        write_record(self.run / 'inputs/rendered.json', self.model)
        deployment_intent.startup_probes(self.run)
        grants = (self.run / 'inputs/startup-0.grants').read_bytes()

        self.assertNotIn(b'private-startup-env-canary', grants)
        self.assertIn(b'PROVIDER_CORE_IN_CONTAINER=1', grants)

    def test_startup_images_follow_roles_when_facts_are_reordered(self) -> None:
        """Reordering an inspection cannot exchange the images receiving file grants."""
        inputs = self.run / 'inputs'
        services = self.model['services']
        worker = services['worker']
        worker['configs'] = [{'source': 'provider', 'target': '/worker.toml'}]

        worker['labels'] = {
            deployment_intent.STATUS_LABEL: json.dumps({'worker': {'path': '/status', 'role': 'worker'}})
        }

        write_record(inputs / 'rendered.json', self.model)
        images = {service['image']: {'id': service['image'], 'user': '1000:1000'} for service in reversed(services.values())}

        (inputs / 'image-facts.json').write_text(json.dumps(images))
        deployment_intent.startup_probes(self.run)
        plans = read_record(inputs / 'startup-plan.json')

        for (role, service) in services.items():
            prefix = inputs / plans[role]['probe']

            self.assertEqual(service['image'].encode() + b'\0', prefix.with_suffix('.image').read_bytes())

    def test_unsupported_projection_is_optional_evidence(self) -> None:
        """The existing projector may refuse a grant without vetoing deployment."""
        with patch('hub.deployment_intent.service_probe', side_effect=ValueError('unsupported grant')):
            deployment_intent.startup_probes(self.run)

        self.assertEqual(b'', (self.run / 'inputs/startup-probes.argv').read_bytes())
        self.assertEqual('ValueError', read_record(self.run / 'inputs/startup-plan.json')['provider']['unavailable'])
        self.assertIsNone(deployment_intent.prepare(self.run, self.model)['services']['provider']['intent'])


class ConfigurationActivationTests(unittest.TestCase):
    """Use the declared grants and committed blobs across checkout changes."""

    def setUp(self) -> None:
        self.checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_DATA_HOME=str(self.store)))
        self.source = self.checkout / 'deployments/production/config'
        self.source.mkdir(parents=True)
        self.settings = self.source / 'provider.toml'
        self.settings.write_text('workers = 1\n')
        (self.source / 'implementations').mkdir()
        (self.source / 'implementations/model.toml').write_text('limit = 4\n')
        self.revision = '0' * 40

        git_bin = self.checkout / 'bin'

        git_bin.mkdir()
        (git_bin / 'git').symlink_to(Path(__file__).with_name('fixtures') / 'deployment_engine.py')
        self.enterContext(patch.dict(os.environ, TEST_ROOT=str(self.checkout), PATH=str(git_bin) + os.pathsep + os.environ['PATH']))
        self.commit_settings()
        self.grants = {
            'services': {
                'provider': {
                    'volumes': [
                        {'type': 'bind', 'source': str(self.source), 'target': '/config', 'read_only': True},
                        {'type': 'bind', 'source': '/credentials', 'target': '/run/private', 'read_only': True},
                    ],
                    'labels': {deployment_intent.STATUS_LABEL: json.dumps({'provider': {'config': '/config/provider.toml'}})},
                },
                'worker': {'configs': [{'source': 'worker', 'target': '/worker.toml'}]},
            },
            'configs': {'worker': {'file': str(self.settings)}},
            'secrets': {'signing': {'file': str(self.checkout / 'secrets/key')}},
        }

    def commit_settings(self) -> None:
        """Only Git transport is absent from the isolated repository checker."""

        committed_files = {
            str(path.relative_to(self.checkout)): path.read_text()
            for path in self.source.rglob('*.toml')
        }

        os.environ['TEST_SOURCES'] = json.dumps(committed_files)

    @contextmanager
    def stage(self, rendered: dict) -> Iterator[Path]:
        """Keep settings available for exactly one admission."""
        store = deployment_intent.configuration_store(self.checkout)

        with tempfile.TemporaryDirectory(dir=store) as probes:
            deployment_intent.capture_configuration(
                rendered,
                checkout_root=self.checkout,
                revision=self.revision,
                probe_directory=Path(probes),
            )

            yield Path(probes)

    def activation_plan(self, rendered: dict, probes: Path) -> tuple[dict, dict[Path, Path]]:
        """Use the same checkout and store as admission."""

        return deployment_intent.activation_plan(rendered, checkout_root=self.checkout, probe_directory=probes)

    def capture(self) -> dict:
        rendered = deepcopy(self.grants)

        with self.stage(rendered) as probes:
            (overrides, pending) = self.activation_plan(rendered, probes)

            deployment_intent.publish_configuration(pending)

        self.assertNotIn('secrets', overrides)
        self.assertEqual(self.grants['services']['provider']['volumes'][1], rendered['services']['provider']['volumes'][1])
        self.assertEqual(rendered['services']['provider']['volumes'][:1], overrides['services']['provider']['volumes'])
        self.assertEqual(rendered['configs'], overrides['configs'])

        return overrides

    def test_checkout_alias_cannot_hide_a_nested_settings_store(self) -> None:
        """The settings root is physical even when the caller uses a logical path."""
        checkout_alias = self.store / 'checkout'
        data_home = self.checkout / 'data'

        checkout_alias.symlink_to(self.checkout, target_is_directory=True)

        with (
            patch.dict(os.environ, XDG_DATA_HOME=str(data_home)),
            self.assertRaisesRegex(ValueError, 'external XDG_DATA_HOME'),
        ):
            deployment_intent.configuration_store(checkout_alias)

        self.assertFalse((data_home / 'hub/configurations').exists())

    def test_admission_and_activation_share_exact_file_and_directory_generations(self) -> None:
        """A renamed mount root would change the startup observation even with identical bytes."""
        rendered = deepcopy(self.grants)

        def generation(path: str) -> tuple[int, int, int]:
            observed = Path(path).stat()

            return (observed.st_dev, observed.st_ino, observed.st_ctime_ns)

        provider = rendered['services']['provider']['volumes'][0]
        worker = rendered['configs']['worker']

        with self.stage(rendered) as probes:
            admitted_directory = generation(provider['source'])
            admitted_file = generation(worker['file'])
            (_, pending) = self.activation_plan(rendered, probes)

            deployment_intent.publish_configuration(pending)

        self.assertEqual(admitted_directory, generation(provider['source']))
        self.assertEqual(admitted_file, generation(worker['file']))

    def test_activation_preserves_an_empty_generation_that_appeared_after_admission(self) -> None:
        """A damaged destination must remain available for diagnosis even if rename could replace it."""
        rendered = deepcopy(self.grants)

        with self.stage(rendered) as probes:
            (_, publications) = self.activation_plan(rendered, probes)
            occupied_path = next(iter(publications.values()))

            occupied_path.mkdir()
            original_inode = occupied_path.stat().st_ino

            with self.assertRaisesRegex(RuntimeError, 'Retry up'):
                deployment_intent.publish_configuration(publications)

            self.assertEqual(original_inode, occupied_path.stat().st_ino)
            self.assertEqual([], list(occupied_path.iterdir()))

    def test_competing_publication_requires_a_fresh_probe_of_the_winner(self) -> None:
        """Two checkouts can admit equal bytes from different inodes concurrently."""
        rendered = deepcopy(self.grants)

        with self.stage(rendered) as probes:
            (_, pending) = self.activation_plan(rendered, probes)
            winner = self.capture()
            settings = Path(winner['configs']['worker']['file'])
            admitted = settings.stat()

            with self.assertRaisesRegex(RuntimeError, 'Retry up'):
                deployment_intent.publish_configuration(pending)

        retry = self.capture()

        self.assertEqual(winner, retry)
        self.assertEqual(admitted.st_ino, settings.stat().st_ino)

    def test_stale_status_label_cannot_leave_the_launcher_on_a_live_checkout_bind(self) -> None:
        """Both files exist. Only the labelled directory would survive checkout changes."""
        provider_service = self.grants['services']['provider']

        provider_service['volumes'].append({
            'type': 'bind',
            'source': str(self.checkout / 'other'),
            'target': '/other',
            'read_only': True,
        })

        (self.checkout / 'other').mkdir()
        (self.checkout / 'other/provider.toml').write_text('workers = 2\n')

        for startup_arguments in (
            ['--config', '/other/provider.toml', '--', '--config', 'private-child-argument'],
            ['--config=/other/provider.toml'],
            ['run', '/other/provider.toml'],
            ['run', '--', '/other/provider.toml'],
        ):
            with self.subTest(launcher=startup_arguments):
                provider_service['command'] = startup_arguments

                with self.assertRaisesRegex(ValueError, 'differs from startup') as refusal:
                    self.capture()

                self.assertNotIn('private-child-argument', str(refusal.exception))

        provider_service['command'] = ['--config', '/config/provider.toml', '--', '--config', 'private-child-argument']

        self.capture()

    def test_status_path_requires_a_grant_even_without_launcher_options(self) -> None:
        """A status label alone cannot grant access to an image-internal file."""
        self.grants['services']['provider']['volumes'].pop(0)

        with self.assertRaisesRegex(ValueError, 'exactly one declared host source'):
            self.capture()

    def test_required_external_mount_must_exist_before_probes_are_created(self) -> None:
        """Check the deployment host without reading or copying credential bytes."""
        credential = self.store / 'missing'
        mount = self.grants['services']['provider']['volumes'][1]

        mount.update(source=str(credential), bind={'create_host_path': False})

        with self.assertRaisesRegex(ValueError, 'provider.*?/run/private') as failure:
            self.capture()

        self.assertIsInstance(failure.exception.__cause__, FileNotFoundError)
        credential.touch(mode=0o600)
        self.capture()

    def test_pull_and_rollback_preserve_the_mount_used_by_running_and_restarted_roles(self) -> None:
        original = self.capture()
        active = Path(original['services']['provider']['volumes'][0]['source'])
        worker = Path(original['configs']['worker']['file'])
        first_generation = active.stat().st_ino
        previous = self.settings.read_bytes()
        self.settings.write_text('workers = 2\n')
        with self.assertRaisesRegex(ValueError, 'differs from commit'):
            self.capture()
        self.commit_settings()
        changed = self.capture()
        self.assertNotEqual(original, changed)
        self.settings.unlink()
        self.settings.symlink_to('/absent')
        with self.assertRaises((OSError, ValueError)):
            self.capture()
        self.assertEqual('workers = 1\n', (active / 'provider.toml').read_text())
        self.assertEqual('workers = 1\n', worker.read_text())
        self.assertEqual('limit = 4\n', (active / 'implementations/model.toml').read_text())
        self.settings.unlink()
        self.settings.write_bytes(previous)
        self.commit_settings()
        self.settings.chmod(0o664)
        self.assertEqual(original, self.capture())
        self.assertEqual(first_generation, active.stat().st_ino)
        self.assertEqual(0o644, worker.stat().st_mode & 0o777)

    def test_provider_change_keeps_unchanged_worker_file_mounted_at_the_same_path(self) -> None:
        """A worker can select one model file from the provider's larger directory."""
        model_settings = self.source / 'implementations/model.toml'
        self.grants['configs']['worker']['file'] = str(model_settings)
        initial_mounts = self.capture()

        self.settings.write_text('workers = 2\n')
        self.commit_settings()
        updated_mounts = self.capture()

        self.assertNotEqual(initial_mounts['services'], updated_mounts['services'])
        self.assertEqual(initial_mounts['configs'], updated_mounts['configs'])

        model_settings.write_text('limit = 8\n')
        self.commit_settings()
        self.assertNotEqual(updated_mounts['configs'], self.capture()['configs'])

    def test_late_mount_failure_leaves_the_service_plan_and_active_settings_unchanged(self) -> None:
        """A damaged worker grant must block publication of new provider settings."""
        original = self.capture()
        active = Path(original['services']['provider']['volumes'][0]['source'])
        damaged = Path(original['configs']['worker']['file'])
        store = self.store / 'hub/configurations'
        published = set(store.iterdir())

        damaged.write_text('workers = 999\n')
        (self.source / 'implementations/model.toml').write_text('limit = 8\n')
        self.commit_settings()
        rendered = deepcopy(self.grants)

        with self.assertRaisesRegex(ValueError, 'damaged configuration'), self.stage(rendered):
            self.fail('Damaged settings reached admission')

        self.assertEqual(self.grants, rendered)
        self.assertEqual(published, set(store.iterdir()))
        self.assertEqual('limit = 4\n', (active / 'implementations/model.toml').read_text())
        self.assertEqual('workers = 999\n', damaged.read_text())

        self.settings.write_text('workers = 2\n')
        self.commit_settings()
        updated = self.capture()

        self.assertEqual('workers = 2\n', Path(updated['configs']['worker']['file']).read_text())

    def test_damaged_generation_cannot_be_repaired_under_a_live_mount(self) -> None:
        original = self.capture()
        active = Path(original['services']['provider']['volumes'][0]['source'])
        (active / 'provider.toml').write_text('workers = 999\n')
        with self.assertRaisesRegex(ValueError, 'configuration'):
            self.capture()
        self.assertEqual('workers = 999\n', (active / 'provider.toml').read_text())

    def test_untracked_override_cannot_disappear_from_a_directory_grant(self) -> None:
        (self.source / 'local.toml').write_text('workers = 77\n')
        with self.assertRaisesRegex(ValueError, 'differ from Git'):
            self.capture()
