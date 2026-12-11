"""Deployment shortcuts require current, complete per-service evidence."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from hub import deployment_intent  # ruffer: ignore[ruff-E402] -- Container admission.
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
            }
            for (role, facts) in desired['services'].items()
        ]

    def test_provider_bootstrap_change_leaves_worker_intent_stable(self) -> None:
        """Credential rotation invalidates the provider without recreating workers."""
        first = deployment_intent.prepare(self.run)

        self.assertEqual(first, deployment_intent.prepare(self.run))
        self.startup('d' * 64)
        changed = deployment_intent.prepare(self.run)

        self.assertNotEqual(first['services']['provider']['intent'], changed['services']['provider']['intent'])
        self.assertEqual(first['services']['worker'], changed['services']['worker'])

    def test_partial_worker_apply_and_missing_declared_health_cannot_converge(self) -> None:
        """A provider token cannot hide an unchanged worker after partial apply."""
        previous = deployment_intent.prepare(self.run)
        self.model['services']['worker']['command'] = ['changed-worker']

        write_record(self.run / 'inputs/rendered.json', self.model)
        current = deployment_intent.prepare(self.run)
        observed = self.observations(current)

        self.assertTrue(deployment_intent.converged(current, observed))
        observed[1]['intent'] = previous['services']['worker']['intent']

        self.assertFalse(deployment_intent.converged(current, observed))
        observed = self.observations(current)
        observed[1]['health'] = None

        self.assertFalse(deployment_intent.converged(current, observed))

    def test_unavailable_sdk_identity_disables_shortcut(self) -> None:
        """Bounded or unsupported bootstrap namespaces retain ordinary up behavior."""
        write_record(self.run / 'logs/startup-0.stdout', {'startup': {'status': 'unavailable'}})
        desired = deployment_intent.prepare(self.run)

        self.assertIsNone(desired['services']['provider']['intent'])
        self.assertFalse(deployment_intent.converged(desired, self.observations(desired)))

    def test_undeclared_worker_file_grants_disable_shortcut(self) -> None:
        """Legacy worker config paths cannot stand in for unobserved file bytes."""
        self.model['services']['worker']['configs'] = [{'source': 'provider', 'target': '/worker.toml'}]

        write_record(self.run / 'inputs/rendered.json', self.model)
        deployment_intent.startup_requests(self.run)
        plan = read_record(self.run / 'inputs/startup-plan.json')

        self.assertEqual('undeclared-sdk', plan['worker']['unavailable'])
        desired = deployment_intent.prepare(self.run)

        self.assertIsNone(desired['services']['worker']['intent'])
        self.assertIsNone(desired['services']['provider']['intent'])
        self.assertFalse(deployment_intent.converged(desired, self.observations(desired)))

    def test_startup_probe_does_not_copy_application_environment(self) -> None:
        """Identity probes keep their guard marker without duplicating env secrets."""
        self.model['services']['provider']['environment'] = {'PRIVATE_TOKEN': 'private-startup-env-canary'}

        write_record(self.run / 'inputs/rendered.json', self.model)
        deployment_intent.startup_requests(self.run)

        write_record(
            self.run / 'inputs/startup-images.jsonl',
            {'id': self.model['services']['provider']['image'], 'user': '65532:65532'},
        )

        deployment_intent.startup_probes(self.run)
        grants = (self.run / 'inputs/startup-0.grants').read_bytes()

        self.assertNotIn(b'private-startup-env-canary', grants)
        self.assertIn(b'PROVIDER_CORE_IN_CONTAINER=1', grants)

    def test_unsupported_projection_is_optional_evidence(self) -> None:
        """The existing projector may refuse a grant without vetoing deployment."""
        deployment_intent.startup_requests(self.run)

        write_record(
            self.run / 'inputs/startup-images.jsonl',
            {'id': self.model['services']['provider']['image'], 'user': '65532:65532'},
        )

        with patch('hub.deployment_intent.service_probe', side_effect=ValueError('unsupported grant')):
            deployment_intent.startup_probes(self.run)

        self.assertEqual(b'', (self.run / 'inputs/startup-probes.argv').read_bytes())
        self.assertEqual('ValueError', read_record(self.run / 'inputs/startup-plan.json')['provider']['unavailable'])
        self.assertIsNone(deployment_intent.prepare(self.run)['services']['provider']['intent'])
