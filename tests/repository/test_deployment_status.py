"""Operational reporting runs the shared controller across a literal port."""

from tools.container_guard import require_container

require_container()

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from hub.deployment_status import STATUS_LABEL, prepare, report
from tests.repository import test_deployment


class StatusDiagnosticTests(unittest.TestCase):
    """Only host-authored reasons cross the public status boundary."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output_path = self.directory / 'probe-0.json'
        self.exit_path = self.directory / 'probe-0.exit-status'
        self.sdk = {'version': '0.17.25', 'content_sha256': 'a' * 64, 'files': 1}

        self.worker = {
            'status': 'ready',
            'role': 'science',
            'phase': 'ready',
            'pid': 7,
            'start_ticks': 11,
            'observation_age_seconds': 1,
        }

        self.rendered = {'name': 'fixture'}

        self.plan = {
            'services': {
                'worker': {
                    'containers': [{'id': 'selected', 'service': 'worker'}],
                    'readiness': 'declared',
                    'request': {'worker': {'path': '/status.json', 'role': 'science'}},
                    'probe': 'probe-0',
                },
            },
            'unexpected': [],
        }

        (self.directory / 'plan.json').write_text(json.dumps(self.plan))

    def observe(self, payload: dict, exit_status: str = '0') -> dict:
        """Render the actual report from owned probe and status records."""
        self.output_path.write_text(json.dumps(payload))
        self.exit_path.write_text(exit_status)

        return report(self.rendered, self.directory)

    def test_hello_summary_accepts_withdrawal_and_rejects_arbitrary_public_fields(self) -> None:
        """Old SDKs omit the field. A missing observation and zero offerings are distinct."""
        provider = {'status': 'connected', 'provider_ref': 'provider:fixture'}
        receipt = {'accepted_at': '2026-12-29T12:00:00+00:00', 'offering_count': 0}
        self.plan['services']['provider'] = self.plan['services'].pop('worker')
        self.plan['services']['provider']['request'] = {'provider': {'config': '/config.toml'}}

        (self.directory / 'plan.json').write_text(json.dumps(self.plan))

        for fields in ({}, {'last_accepted_hello': None}, {'last_accepted_hello': receipt}):
            observed = self.observe({'sdk': self.sdk, 'provider': provider | fields})

            self.assertEqual(provider | fields, observed['services']['provider']['probe']['provider'])

        for invalid in (
            {'accepted_at': 'PRIVATE'},
            {'accepted_at': '2026-01-01T01:00:00+01:00'},
            {'offering_count': True},
            {'offering_count': 65},
            {'description': 'PRIVATE'},
        ):
            observed = self.observe({'sdk': self.sdk, 'provider': provider | {'last_accepted_hello': receipt | invalid}})

            self.assertEqual('degraded', observed['status'])
            self.assertNotIn('PRIVATE', json.dumps(observed))

    def test_rejections_name_the_field_without_echoing_untrusted_probe_values(self) -> None:
        secret = 'PRIVATE-PROBE-PAYLOAD-CANARY'

        for (payload, expected_fact) in (
            ({'sdk': {'version': secret}, 'worker': self.worker}, 'SDK identity'),
            ({'sdk': self.sdk | {'version': {secret: secret}}, 'worker': self.worker}, 'SDK version'),
            ({'sdk': self.sdk, 'worker': self.worker | {'pid': secret}}, "identity_field='pid'"),
            ({'sdk': self.sdk, 'worker': self.worker | {'role': secret}}, 'requested worker'),
            ({'sdk': self.sdk, 'worker': self.worker | {'observation_age_seconds': secret}}, 'observation_age_seconds'),
            ({'sdk': self.sdk, 'worker': self.worker, secret: secret}, 'only SDK identity'),
        ):
            with self.subTest(expected_fact=expected_fact):
                observed = self.observe(payload)
                worker = observed['services']['worker']

                self.assertEqual('degraded', observed['status'])
                self.assertEqual('failed', worker['status'])
                self.assertEqual('invalid-probe-output', worker['failure'])
                self.assertIn(expected_fact, worker['failure_detail'])
                self.assertNotIn(secret, json.dumps(observed, allow_nan=False))

    def test_read_and_parse_failures_identify_the_record_without_echoing_its_contents(self) -> None:
        secret = 'PRIVATE-RECORD-CANARY'
        valid_output = json.dumps({'sdk': self.sdk, 'worker': self.worker})
        nesting_depth = sys.getrecursionlimit() + 100
        nested_output = '[' * nesting_depth + json.dumps(secret) + ']' * nesting_depth

        for (raw_status, raw_output, expected_stage) in (
            (secret, valid_output, 'exit-status'),
            ('0', 'not-json-' + secret, 'output'),
            ('0', nested_output, 'output'),
            (None, valid_output, 'exit-status'),
            ('0', None, 'output'),
        ):
            with self.subTest(expected_stage=expected_stage, missing=(raw_status is None) or (raw_output is None)):
                self.exit_path.unlink(missing_ok=True)
                self.output_path.unlink(missing_ok=True)

                if raw_status is not None:
                    self.exit_path.write_text(raw_status)

                if raw_output is not None:
                    self.output_path.write_text(raw_output)

                observed = report(self.rendered, self.directory)
                worker = observed['services']['worker']

                self.assertEqual('degraded', observed['status'])
                self.assertEqual('invalid-probe-output', worker['failure'])
                self.assertIn(expected_stage, worker['failure_detail'])
                self.assertNotIn(secret, json.dumps(observed, allow_nan=False))

    def test_integer_ages_do_not_overflow_float_checks_and_bad_ages_stay_failed(self) -> None:
        large_age = 10**400
        observed = self.observe({'sdk': self.sdk, 'worker': self.worker | {'observation_age_seconds': large_age}})

        self.assertEqual('observed', observed['status'])
        self.assertEqual(large_age, observed['services']['worker']['probe']['worker']['observation_age_seconds'])

        for age in (True, -large_age, float('nan'), float('inf'), float('-inf')):
            with self.subTest(age_type=type(age)):
                observed = self.observe({'sdk': self.sdk, 'worker': self.worker | {'observation_age_seconds': age}})

                self.assertEqual('degraded', observed['status'])
                self.assertIn('observation_age_seconds', observed['services']['worker']['failure_detail'])
                json.dumps(observed, allow_nan=False)

    def test_valid_partial_failure_keeps_evidence_without_claiming_readiness(self) -> None:
        observed = self.observe({'sdk': self.sdk, 'failure': {'exception_type': 'OSError'}}, '1')
        worker = observed['services']['worker']

        self.assertEqual('degraded', observed['status'])
        self.assertEqual('failed', worker['status'])
        self.assertEqual(self.sdk, worker['probe']['sdk'])
        self.assertEqual('OSError', worker['probe']['failure']['exception_type'])
        self.assertNotIn('worker', worker['probe'])
        self.assertNotIn('failure_detail', worker)

    def test_unexplained_probe_exit_keeps_partial_evidence_and_points_to_private_stderr(self) -> None:
        """A valid SDK identity can arrive before a probe crashes."""
        (self.directory / 'probe-0.stderr').write_text('PRIVATE-CAUSE')
        status_report = self.observe({'sdk': self.sdk}, '23')
        worker_status = status_report['services']['worker']

        self.assertEqual('degraded', status_report['status'])
        self.assertEqual('failed', worker_status['status'])
        self.assertEqual(23, worker_status['exit_status'])
        self.assertEqual(self.sdk, worker_status['probe']['sdk'])
        self.assertIn('logs/status/probe-0.stderr', worker_status['failure_detail'])
        self.assertNotIn('PRIVATE-CAUSE', json.dumps(status_report))

    def test_declaration_failures_explain_the_contract_without_echoing_labels(self) -> None:
        secret = 'PRIVATE-DECLARATION-CANARY'
        nesting_depth = sys.getrecursionlimit() + 100
        nested_declaration = '[' * nesting_depth + json.dumps(secret) + ']' * nesting_depth

        for (case_index, (declaration, expected_fact)) in enumerate(
            (
                (secret, 'valid JSON object'),
                (nested_declaration, 'JSON object'),
                (json.dumps({secret: secret}), 'unexpected_section_count=1'),
                (json.dumps({'worker': {'path': secret, 'role': 'science'}}), "path_field='path'"),
                (json.dumps({'worker': None}), 'type(settings)'),
                (json.dumps({'worker': {'path': '/status.json', 'role': None}}), "input_field='role'"),
                (
                    json.dumps({'worker': {'path': '/status.json', 'role': 'science', secret: secret}}),
                    'unexpected_status_field_count=1',
                ),
                (
                    json.dumps({'provider': {'config': '/config.toml', 'proxy_socket': secret}}),
                    "missing_proxy_field='clients_factory'",
                ),
                (
                    json.dumps({'provider': {'config': '/config.toml', 'clients_factory': secret}}),
                    "missing_proxy_field='proxy_socket'",
                ),
                (
                    json.dumps(
                        {
                            'provider': {
                                'config': '/config.toml',
                                'clients_factory': secret,
                                'proxy_socket': '/proxy.sock',
                            }
                        }
                    ),
                    'module:function',
                ),
            )
        ):
            with self.subTest(case_index=case_index):
                directory = self.directory / str(case_index)

                directory.mkdir()
                rendered = {'name': 'fixture', 'services': {'worker': {'labels': {STATUS_LABEL: declaration}}}}

                prepare(rendered, [], directory, checkout_root=self.directory)
                observed = report(rendered, directory)
                worker = observed['services']['worker']

                self.assertEqual('degraded', observed['status'])
                self.assertEqual('invalid-declaration', worker['readiness'])
                self.assertIn('Cannot', worker['readiness_detail'])
                self.assertIn(expected_fact, worker['readiness_detail'])
                self.assertNotIn(secret, json.dumps(observed, allow_nan=False))


class StructuredStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_deployment.DeploymentTests('runTest')

        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.command[2] = 'status'
        path = self.fixture.root / 'rendered.json'
        rendered = json.loads(path.read_text())
        rendered['services']['worker'] = rendered['services'].pop('input-worker')
        roles = json.loads(self.fixture.environment['TEST_ROLES'])
        roles[test_deployment.WORKER_ID] = 'worker'
        self.fixture.environment['TEST_ROLES'] = json.dumps(roles)

        declarations = {
            'provider': {'provider': {'config': '/config.toml'}},
            'worker': {'worker': {'path': '/status.json', 'role': 'fixture'}},
        }

        for (role, request) in declarations.items():
            rendered['services'][role]['labels'] = {'io.nmr-provider-tools.status': json.dumps(request)}

        path.write_text(json.dumps(rendered))

    def execute(self, **changes: str) -> subprocess.CompletedProcess[str]:
        return self.fixture.execute(TEST_CONTAINERS=test_deployment.DEPLOYED_IDS, **changes)

    def test_probe_failure_preserves_restart_and_health_diagnostics(self) -> None:
        """An invalid response cannot hide independent engine failures or leak its body."""
        compose_path = self.fixture.root / 'rendered.json'
        deployment = json.loads(compose_path.read_text())
        deployment['services']['provider']['restart'] = 'unless-stopped'
        compose_path.write_text(json.dumps(deployment))

        probe_run = self.execute(TEST_FAILURE='unhealthy', TEST_STATUS_OUTPUT='private-probe-body')

        self.assertNotEqual(0, probe_run.returncode)
        self.assertNotIn('private-probe-body', probe_run.stdout)
        provider_status = json.loads(probe_run.stdout)['services']['provider']

        self.assertEqual('invalid-probe-output', provider_status['failure'])
        self.assertIn('probe output', provider_status['failure_detail'])
        self.assertIn('unless-stopped', provider_status['failure_detail'])
        self.assertIn('healthy', provider_status['failure_detail'])

    def test_good_probe_cannot_hide_policy_drift_or_unhealthy_container(self) -> None:
        for fault in ('drift', 'unhealthy'):
            with self.subTest(fault=fault):
                result = self.execute(TEST_FAILURE=fault)
                self.assertNotEqual(0, result.returncode)
                report = json.loads(result.stdout)
                self.assertEqual('degraded', report['status'])
                provider = report['services']['provider']
                self.assertEqual('failed', provider['status'])
                self.assertEqual('connected', provider['probe']['provider']['status'])
                self.assertIn('failure_detail', provider)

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
        probes = [json.loads(command[-1]) for command in commands if 'exec' in command]

        self.assertIn({'provider': {'config': '/config.toml', 'include_last_hello': True}}, probes)

        self.assertFalse(
            any(
                (word in command)
                for command in commands
                for word in ('create', 'start', 'stop', 'up', 'down')
            )
        )

    def test_incomplete_inspection_never_executes_a_status_probe(self) -> None:
        """Do not probe a subset when the engine omitted a selected container."""
        inspection = self.execute(TEST_FAILURE='missing-container')

        self.assertNotEqual(0, inspection.returncode)
        self.assertIn('complete engine inventory', inspection.stderr)
        self.assertFalse(any(('exec' in command) for command in self.fixture.commands()))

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
                self.assertNotIn(secret, completed.stderr)
                self.assertIn('logs/status/probe-0.stderr', completed.stderr)
                self.assertIn('logs/status/probe-1.stderr', completed.stderr)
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
        retired_id = '3' * 64
        roles = json.loads(self.fixture.environment['TEST_ROLES']) | {retired_id: 'retired-worker'}

        extra = self.fixture.execute(
            TEST_CONTAINERS=test_deployment.DEPLOYED_IDS + retired_id + '\n',
            TEST_ROLES=json.dumps(roles),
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
