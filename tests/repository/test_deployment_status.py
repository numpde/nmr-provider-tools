"""Operational reporting runs the shared controller across a literal port."""

from tools.container_guard import require_container

require_container()

import json
import subprocess
import unittest

from tests.repository import test_deployment


class StructuredStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_deployment.DeploymentTests('runTest')

        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.command[2] = 'status'
        path = self.fixture.root / 'rendered.json'
        rendered = json.loads(path.read_text())
        rendered['services']['worker'] = rendered['services'].pop('input-worker')

        declarations = {
            'provider': {'provider': {'config': '/config.toml'}},
            'worker': {'worker': {'path': '/status.json', 'role': 'fixture'}},
        }

        for (role, request) in declarations.items():
            rendered['services'][role]['labels'] = {'io.nmr-provider-tools.status': json.dumps(request)}

        path.write_text(json.dumps(rendered))

    def execute(self, **changes: str) -> subprocess.CompletedProcess[str]:
        return self.fixture.execute(TEST_CONTAINERS='provider\n'
            'worker\n',
            **changes)

    def test_fixed_probe_and_literal_data_cover_provider_and_worker_without_mutation(self) -> None:
        completed = self.execute(TEST_STATUS_VERSION='1!0.17.23.dev1+local')

        self.assertEqual(0, completed.returncode, completed.stderr)
        report = json.loads(completed.stdout)

        self.assertEqual('observed', report['status'])
        self.assertEqual('1!0.17.23.dev1+local', report['services']['provider']['probe']['sdk']['version'])
        self.assertEqual('connected', report['services']['provider']['probe']['provider']['status'])
        self.assertEqual(7, report['services']['worker']['probe']['worker']['pid'])

        self.assertTrue(
            all(
                ('status_descriptor' not in member)
                for item in report['services'].values()
                for member in item['containers']
            )
        )

        commands = self.fixture.commands()

        self.assertEqual(2, sum(('exec' in command) for command in commands))

        self.assertFalse(
            any(
                (word in command)
                for command in commands
                for word in ('create', 'start', 'stop', 'up', 'down')
            )
        )

    def test_malformed_or_arbitrary_container_output_is_private_failed_evidence(self) -> None:
        secret = 'private-status-output-canary'

        for payload in (
            '',
            'not-json-' + secret,
            json.dumps({'credentials': secret}),
            json.dumps({'sdk': {'version': secret}}),
        ):
            with self.subTest(payload=payload):
                completed = self.execute(TEST_STATUS_OUTPUT=payload, TEST_STATUS_EXIT='1')

                self.assertNotEqual(0, completed.returncode)
                report = json.loads(completed.stdout)

                self.assertEqual('degraded', report['status'])
                self.assertNotIn(secret, completed.stdout)
                self.assertTrue(all((item['status'] == 'failed') for item in report['services'].values()))

    def test_unsupported_status_is_not_reported_as_worker_readiness(self) -> None:
        path = self.fixture.root / 'rendered.json'
        rendered = json.loads(path.read_text())

        rendered['services']['worker'].pop('labels')
        path.write_text(json.dumps(rendered))
        completed = self.execute()

        self.assertEqual(0, completed.returncode, completed.stderr)
        worker = json.loads(completed.stdout)['services']['worker']

        self.assertEqual('unsupported', worker['readiness'])
        self.assertEqual('unprobed', worker['status'])
        self.assertNotIn('probe', worker)

    def test_extra_or_foreign_containers_cannot_appear_as_a_complete_observation(self) -> None:
        extra = self.fixture.execute(
            TEST_CONTAINERS='provider\n'
                'worker\n'
                'old-worker\n',
            TEST_ROLES=json.dumps({'old-worker': 'retired-worker'})
        )

        self.assertNotEqual(0, extra.returncode)
        extra_report = json.loads(extra.stdout)

        self.assertEqual('degraded', extra_report['status'])
        self.assertEqual('retired-worker', extra_report['unexpected_containers'][0]['service'])
        self.fixture.reset_commands()
        foreign = self.execute(TEST_PROJECT='another-project')

        self.assertNotEqual(0, foreign.returncode)
        self.assertEqual('foreign-deployment', json.loads(foreign.stdout)['services']['provider']['readiness'])
        self.assertFalse(any(('exec' in command) for command in self.fixture.commands()))


if __name__ == '__main__':
    unittest.main()
