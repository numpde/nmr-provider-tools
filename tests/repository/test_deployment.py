"""The shared deployment owner retains evidence and joins actual child cleanup."""

from tools.container_guard import require_container

require_container()

import fcntl
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

from hub.image_build import capture_contexts
from hub.work import allocate_run, publish_images, read_record, write_record
from tests.repository.fixtures.hub import issued_hub, observe_report_lease

ROOT = Path(__file__).resolve().parents[2]
PROVIDER_ID = '1' * 64
WORKER_ID = '2' * 64

DEPLOYED_IDS = (
    f'{PROVIDER_ID}\n'
    f'{WORKER_ID}\n'
)


class DeploymentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix='mol-deployment-')

        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

        self.hub_environment = issued_hub(self, self.root)

        (self.root / 'deployments').mkdir()
        adapter = self.root / 'make/deploy.sh'

        adapter.parent.mkdir()

        adapter.write_text(r'''#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$HUB_RELEASE_ROOT/tools/deployment.sh"
deployment_compose_argv() { printf 'compose\0--project-directory\0%s\0' "$1" > "$3"; }
deployment_admit() {
    [[ ! -v GIT_DIR && ! -v GIT_WORK_TREE && ! -v GIT_CONFIG_COUNT ]]
    for name in projection native config; do
        deployment_plan python3 -B -c '
import json,sys
from pathlib import Path
from hub import deployment
if not Path(deployment.__file__).is_relative_to(Path(sys.argv[4]).parent / "hub"):
    raise SystemExit("Admission used a different SDK tree from the operation snapshot")
rendered = json.load(open(sys.argv[1]))
image = deployment.observed_service_images(rendered, ("provider",), image_facts_path=Path(sys.argv[4]))["provider"]
name = sys.argv[3]
if name == "config":
    deployment.service_probe(rendered, "provider", image, sys.argv[2], [name], [])
else:
    request = json.dumps({name: "private input" * 8192}).encode()
    deployment.capacity_probe(sys.argv[2], (image["id"], request), ["-m", name])
' "$2" "$3/inputs/$name" "$name" "$3/inputs/image-facts.json"
    done
    if [[ ${TEST_FAILURE-} == volume ]]; then printf 'missing-checkpoint\0' > "$3/inputs/config.volumes"; fi
    if [[ ${TEST_FAILURE-} == outside-image ]]; then printf 'unselected:image\0' > "$3/inputs/projection.image"; fi
    if [[ ${TEST_PROBE_REFERENCE-} ]]; then printf '%s\0' "$TEST_PROBE_REFERENCE" > "$3/inputs/projection.image"; fi
    deployment_probe projection
    deployment_probe native
    deployment_probe config
}
export TEST_BUILD_OWNER=$BASHPID
deployment_run "$root" "$@"
printf 'unreachable\n' > "$root/after-owner"
''')

        (self.root / 'deployments/local').mkdir(parents=True)
        configuration = self.root / 'provider.toml'

        configuration.write_text('[provider]\n')

        rendered = {
            'name': 'fixture',
            'configs': {'provider': {'file': str(configuration)}},
            'services': {
                'provider': {
                    'image': 'provider:fixture',
                    'network_mode': 'none',
                    'command': ['--config', '/config.toml'],
                    'configs': [{'source': 'provider', 'target': '/config.toml'}],
                    'read_only': True,
                },
                'input-worker': {
                    'image': 'sha256:' + 'c' * 64,
                    'command': ['--source-cache', '--scratch', '/scratch', '--', 'worker'],
                },
            },
        }

        (self.root / 'rendered.json').write_text(json.dumps(rendered))
        (self.root / 'bin').mkdir()

        for name in ('git', 'docker', 'rm'):
            (self.root / 'bin' / name).symlink_to(ROOT / 'tests/repository/fixtures/deployment_engine.py')

        self.published_image = 'sha256:' + 'b' * 64
        self.environment = dict(
            os.environ | self.hub_environment,
            TEST_ROOT=str(self.root),
            TEST_PUBLISHED_IMAGE=self.published_image,
            TEST_ROLES=json.dumps({PROVIDER_ID: 'provider', WORKER_ID: 'input-worker'}),
            TEST_AFTER_CONTAINERS=DEPLOYED_IDS,
            PATH=str(self.root / 'bin') + os.pathsep + os.environ['PATH'],
        )

        self.bake_target = {'context': 'provider', 'dockerfile': 'Dockerfile', 'tags': ['provider:fixture']}

        declaration = {'image': 'provider:fixture', 'build': {'context': 'provider', 'dockerfile': 'Dockerfile'}}
        declarations = {'x-build-targets': {'provider': declaration}, 'services': {'provider': declaration}}

        (self.root / 'compose').mkdir()
        write_record(self.root / 'compose/images.yaml', declarations)

        sources = {
            'provider/Dockerfile': 'FROM scratch\n'
            'COPY app.py /app.py\n',
            'provider/app.py': 'VALUE = 1\n'
        }

        for (name, content) in sources.items():
            path = self.root / name

            path.parent.mkdir(exist_ok=True)
            path.write_text(content)

        self.environment['TEST_SOURCES'] = json.dumps(sources)

        build_run = allocate_run(
            self.root,
            'build',
            {
                'profile': 'provider',
                'engine': 'unix:///fixture.sock',
                'revision': '0' * 40,
                'dependencies': [],
                'hub': read_record(self.root / 'hub/release.json'),
            },
            'images.json',
        )

        for (name, record) in {
            'compose.json': declarations,
            'target.json': {'target': {'provider': self.bake_target}},
            'sources.json': {'contexts': []},
            'package.json': None,
        }.items():
            write_record(build_run / 'inputs' / name, record)

        with patch.dict(os.environ, self.environment):
            capture_contexts(repository_root=self.root, run_directory=build_run, profile_name='provider')

        (build_run / 'inputs/image.id').write_text(self.published_image + '\n')
        publish_images(self.root, build_run, build_run / 'inputs/image.id', ['provider:fixture'])

        self.command = ['bash', str(self.root / 'make/deploy.sh'), 'up', 'unix:///fixture.sock', 'local']

    def execute(self, **changes: str) -> subprocess.CompletedProcess[str]:
        # This bounds the entire CLI, including every profile and its cleanup.
        # A two-profile build took 51 s at 0.4 CPU. Signal checks have separate deadlines.
        return subprocess.run(
            self.command,
            cwd=self.root,
            env=self.environment | changes,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def commands(self) -> list[list[str]]:
        return [
            json.loads(command_path.read_text())
            for command_path in sorted((self.root / 'commands').glob('*.json'))
        ]

    def reset_commands(self) -> None:
        """Remove each fake command record before the next subcase."""

        for command_path in (self.root / 'commands').glob('*.json'):
            command_path.unlink()

    def deployment_runs(self):
        return sorted((self.root / 'tmp').glob('*_deployment*'))

    def run_directory(self):
        return self.deployment_runs()[-1]

    def container_snapshot(self, observation_phase: str) -> list[dict[str, object]]:
        """Read the complete snapshot published by the actual shell owner."""
        snapshot_path = self.run_directory() / 'logs' / f'containers.{observation_phase}.jsonl'

        return [json.loads(container_json) for container_json in snapshot_path.read_text().splitlines()]

    def enable_declared_recovery(self):
        """Give the Engine fixture complete identities and a declared SDK port."""
        model = read_record(self.root / 'rendered.json')

        model['services']['provider']['labels'] = {
            'io.nmr-provider-tools.status': json.dumps({'provider': {'config': '/config.toml'}}),
        }

        write_record(self.root / 'rendered.json', model)

        self.environment.update(TEST_CONTAINERS=DEPLOYED_IDS)

    def test_repeat_up_and_atomic_startup_change_use_current_evidence(self):
        """Identical up is read-only; replaced credentials force owned convergence."""
        self.enable_declared_recovery()
        first = self.execute()

        self.assertEqual(0, first.returncode, first.stderr)
        self.reset_commands()
        repeated = self.execute()

        self.assertEqual(0, repeated.returncode, repeated.stderr)

        (inspection,) = [command for command in self.commands() if ('image' in command) and ('inspect' in command)]
        inspected_ids = [argument for argument in inspection if argument.startswith('sha256:')]

        self.assertCountEqual([self.published_image, 'sha256:' + 'c' * 64], inspected_ids)
        self.assertFalse(any((word in command) for command in self.commands() for word in ('stop', 'up')))
        receipt = read_record(self.run_directory() / 'deployment.json')

        self.assertTrue(receipt['converged'])
        self.assertFalse(receipt['mutation_attempted'])
        self.assertNotIn('compose_completed', receipt)
        replacement = self.root / 'provider.replacement'

        replacement.write_text('[provider]\n'
            'revision = 2\n')

        previous = Path(read_record(self.root / 'project.applied.json')['configs']['provider']['file'])
        replacement.replace(self.root / 'provider.toml')
        self.assertEqual('[provider]\n', previous.read_text())
        self.reset_commands()
        changed = self.execute()

        self.assertEqual(0, changed.returncode, changed.stderr)
        self.assertTrue(any(('stop' in command) for command in self.commands()))
        self.assertTrue(any(('up' in command) for command in self.commands()))

    def test_lost_up_ack_retries_without_repeating_effect_or_inventing_outcome(self):
        """A normal retry observes applied state and closes only the abandoned wrapper."""
        self.enable_declared_recovery()
        failed = self.execute(TEST_FAILURE='compose-ack-lost')

        self.assertEqual(7, failed.returncode, failed.stderr)
        engine_commands = self.commands()
        removals = [position for (position, invocation) in enumerate(engine_commands) if 'rm' in invocation]
        first_stop = next(position for (position, invocation) in enumerate(engine_commands) if 'stop' in invocation)

        self.assertEqual(sum(('create' in invocation) for invocation in engine_commands), len(removals))
        self.assertLess(max(removals), first_stop)
        old = self.run_directory()

        self.assertTrue(old.name.endswith('.in-progress'))
        self.reset_commands()
        recovered = self.execute()

        self.assertEqual(0, recovered.returncode, recovered.stderr)
        self.assertFalse(any((word in command) for command in self.commands() for word in ('stop', 'up')))
        archived = old.with_name(old.name.removesuffix('.in-progress') + '.failed')
        facts = read_record(archived / 'deployment.json')

        self.assertEqual('abandoned', facts['wrapper_state'])
        self.assertEqual('unknown', facts['original_effect_outcome'])
        self.assertIsNone(facts['original_exit_status'])

    def test_changed_worker_declaration_and_borrowed_wrapper_never_false_converge(self):
        """Per-service intent rejects partial apply; live borrowers prevent recovery."""
        self.enable_declared_recovery()
        first = self.execute()

        self.assertEqual(0, first.returncode, first.stderr)
        model = read_record(self.root / 'rendered.json')
        model['services']['input-worker']['environment'] = {'REVISION': 'changed'}

        write_record(self.root / 'rendered.json', model)
        self.reset_commands()
        changed = self.execute(TEST_FAILURE='compose-ack-lost')

        self.assertEqual(7, changed.returncode, changed.stderr)
        self.assertTrue(any(('up' in command) for command in self.commands()))
        old = self.run_directory()

        self.reset_commands()
        blocked = self.execute(TEST_BORROWED_RUN=old.name)

        self.assertNotEqual(0, blocked.returncode)
        self.assertTrue(old.exists())
        self.assertFalse(any((word in command) for command in self.commands() for word in ('stop', 'up')))

    def test_recovery_rechecks_a_changed_inventory_once_and_still_requires_complete_evidence(self) -> None:
        """A disappearing worker cannot hide a retained mount or justify another Compose effect."""
        self.enable_declared_recovery()
        interrupted = self.execute(TEST_FAILURE='compose-ack-lost')

        self.assertEqual(7, interrupted.returncode)
        original_run = self.run_directory()
        inventory_count = self.root / 'recovery-inventories'

        self.reset_commands()

        for (engine_fault, scans, borrowed_run) in (
            ('unreadable-worker', 2, ''),
            ('changing-inventory', 4, ''),
            ('retiring-worker', 4, original_run.name),
            ('retiring-worker', 4, ''),
        ):
            with self.subTest(engine_fault=engine_fault, borrowed_run=borrowed_run):
                inventory_count.write_text('0')
                retry_result = self.execute(TEST_FAILURE=engine_fault, TEST_BORROWED_RUN=borrowed_run)

                self.assertEqual(scans, int(inventory_count.read_text()), retry_result.stderr)
                self.assertIn('unrelated worker', retry_result.stderr)

                if (engine_fault == 'retiring-worker') and (not borrowed_run):
                    self.assertEqual(0, retry_result.returncode, retry_result.stderr)
                    self.assertFalse(original_run.exists())
                else:
                    self.assertNotEqual(0, retry_result.returncode)
                    self.assertTrue(original_run.exists())

        self.assertFalse(any((word in engine_call) for engine_call in self.commands() for word in ('stop', 'up')))

    def test_up_leaves_restarting_and_paused_services_under_their_existing_owner(self):
        for state in ('restarting', 'paused', 'starting'):
            with self.subTest(state=state):
                self.reset_commands()
                result = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n', TEST_FAILURE=state)

                self.assertNotEqual(0, result.returncode)
                self.assertIn(state, result.stderr)
                self.assertFalse(any(word in command for command in self.commands() for word in ('stop', 'up', 'down')))
                self.assertFalse(any(command[-2] == 'start' for command in self.commands()))

    def test_resume_waits_for_declared_health_before_verifying_the_same_provider(self):
        self.enable_declared_recovery()
        model = read_record(self.root / 'rendered.json')
        model['services']['provider']['healthcheck'] = {'test': ['CMD', 'ready']}
        write_record(self.root / 'rendered.json', model)
        first = self.execute()
        self.assertEqual(0, first.returncode, first.stderr)
        (self.root / 'provider.stopped').touch()
        self.reset_commands()
        result = self.execute(TEST_STATE='{"Running":false,"ExitCode":1}', TEST_FAILURE='warming')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse((self.root / 'warming').exists())
        self.assertFalse(any(('up' in command) or ('stop' in command) for command in self.commands()))

    def test_up_resumes_only_the_matching_failed_provider_without_replacing_workers(self):
        """An explicit up may start the admitted provider without replacing a worker."""
        self.enable_declared_recovery()
        first = self.execute()
        self.assertEqual(0, first.returncode, first.stderr)
        (self.root / 'provider.stopped').touch()
        failed = json.dumps({'Running': False, 'ExitCode': 1})

        self.reset_commands()
        blocked = self.execute(TEST_STATE=failed, TEST_FAILURE='oom')
        self.assertNotEqual(0, blocked.returncode)
        self.assertFalse(any((command[-2] == 'start') or ('up' in command) for command in self.commands()))

        for fault in ('exited-again', ''):
            self.reset_commands()
            result = self.execute(TEST_STATE=failed, TEST_FAILURE=fault)
            self.assertEqual(not fault, result.returncode == 0, result.stderr)
            self.assertFalse(any(word in command for command in self.commands() for word in ('stop', 'up', 'down')))
            starts = [command[-1] for command in self.commands() if command[-2] == 'start']
            self.assertEqual([PROVIDER_ID], starts)

        self.assertTrue(read_record(self.run_directory() / 'deployment.json')['provider_resumed'])
        self.reset_commands()
        converged = self.execute()
        self.assertEqual(0, converged.returncode, converged.stderr)
        self.assertFalse(any((command[-2] == 'start') or ('up' in command) for command in self.commands()))

        (self.root / 'provider.stopped').touch()
        (self.root / 'provider.toml').write_text('[provider]\nrevision = 2\n')
        self.reset_commands()
        changed = self.execute(TEST_STATE=failed)
        self.assertNotEqual(0, changed.returncode)
        self.assertFalse(any((command[-2] == 'start') or ('up' in command) for command in self.commands()))

    def test_lost_stop_ack_skips_confirmed_stopped_provider_on_retry(self):
        """An already cleanly stopped provider needs no second stop command."""
        self.enable_declared_recovery()
        stopped = self.execute(TEST_FAILURE='stop')

        self.assertEqual(7, stopped.returncode, stopped.stderr)
        self.reset_commands()
        retried = self.execute()

        self.assertEqual(0, retried.returncode, retried.stderr)
        self.assertFalse(any(('stop' in command) for command in self.commands()))
        self.assertTrue(any(('up' in command) for command in self.commands()))

    def test_up_preserves_exact_start_options_and_terminal_receipt(self) -> None:
        result = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n', TEST_MOVE_ALIAS='1')

        self.assertEqual(0, result.returncode, result.stderr)
        commands = self.commands()
        stop = next(command for command in commands if 'stop' in command)

        self.assertEqual(['--signal', 'SIGTERM', '--timeout', '-1', PROVIDER_ID], stop[stop.index('stop') + 1 :])

        self.assertEqual(
            ['-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150'],
            next(
                command[command.index('up') + 1 :]
                for command in commands
                if 'up' in command
            ),
        )

        self.assertEqual(['projection', 'native', 'config'], (self.root / 'probes').read_text().splitlines())
        creates = [command for command in commands if 'create' in command]

        self.assertEqual(3, len(creates))
        self.assertTrue((self.root / 'alias-moved').exists())
        up = next(command for command in commands if 'up' in command)
        run = self.run_directory()
        override = run / 'inputs/images.override.json'
        invocation_override = run.with_name(run.name + '.in-progress') / 'inputs/images.override.json'

        self.assertEqual(str(invocation_override), up[up.index('-f') + 1])

        self.assertEqual(self.published_image, read_record(override)['services']['provider']['image'])

        active = Path(read_record(self.root / 'project.applied.json')['configs']['provider']['file'])
        observed = active.stat()
        probe = read_record(self.root / 'probe.json')
        admitted = probe['source']

        self.assertFalse(active.is_relative_to(self.root))
        self.assertEqual('[provider]\n', active.read_text())
        self.assertEqual(probe['generation'], [observed.st_dev, observed.st_ino, observed.st_mtime_ns, observed.st_ctime_ns])

        for command in creates:
            self.assertIn(self.published_image, command)
            self.assertEqual('none', command[command.index('--network') + 1])
            self.assertEqual('65532:65532', command[command.index('--user') + 1])
            self.assertIn('--read-only', command)

        for capacity_worker in creates[:2]:
            self.assertIn('--interactive', capacity_worker)
            self.assertNotIn('--mount', capacity_worker)
            self.assertNotIn('private input', str(capacity_worker))

        self.assertIn(f'type=bind,src={admitted},dst=/config.toml,readonly', creates[2])

        self.assertLess(commands.index(creates[-1]), commands.index(stop))
        self.assertEqual('success', json.loads((self.run_directory() / 'deployment.json').read_text())['outcome'])
        self.assertFalse((self.root / 'after-owner').exists())

    def test_complete_snapshots_retain_comparable_public_state_without_credentials(self) -> None:
        """Both observations use one public schema, including absent health."""
        secret_canary = 'private-fixture-environment-value'

        result = self.execute(TEST_CONTAINERS=DEPLOYED_IDS, TEST_CANARY=secret_canary)

        self.assertEqual(0, result.returncode, result.stderr)
        before_snapshot = self.container_snapshot('before')
        after_snapshot = self.container_snapshot('after')

        public_fields = {
            'id',
            'working_dir',
            'project',
            'service',
            'name',
            'image',
            'status',
            'running',
            'oom_killed',
            'exit_code',
            'restart_policy',
            'restarts',
            'started_at',
            'health',
            'status_descriptor',
            'intent',
        }

        self.assertEqual([PROVIDER_ID, WORKER_ID], [container_state['id'] for container_state in before_snapshot])
        self.assertEqual([PROVIDER_ID, WORKER_ID], [container_state['id'] for container_state in after_snapshot])

        for phase_snapshot in (before_snapshot, after_snapshot):
            self.assertEqual([None, 'healthy'], [container_state['health'] for container_state in phase_snapshot])

            for container_state in phase_snapshot:
                self.assertEqual(public_fields, set(container_state))
                self.assertTrue(container_state['running'])
                self.assertEqual('running', container_state['status'])
                self.assertEqual(0, container_state['restarts'])

        self.assertNotEqual(before_snapshot[0]['image'], after_snapshot[0]['image'])
        self.assertNotEqual(before_snapshot[0]['started_at'], after_snapshot[0]['started_at'])

        for snapshot_path in (self.run_directory() / 'logs').glob('containers.*.jsonl'):
            self.assertNotIn(secret_canary, snapshot_path.read_text())
            self.assertEqual(0o600, snapshot_path.stat().st_mode & 0o777)

        for command in self.commands():
            if 'inspect' in command:
                self.assertNotIn('.Config.Env', ' '.join(command))
                self.assertNotIn('{{json .Config}}', ' '.join(command))

        self.assertFalse((self.run_directory() / 'inputs/containers.jsonl').exists())
        self.assertFalse(any((self.run_directory() / 'logs').glob('containers.*.partial')))

    def test_probe_requires_an_inspected_image_even_after_admission(self) -> None:
        """A projected reference must use its inspected ID or stop before creation."""
        refused = self.execute(TEST_FAILURE='outside-image')
        self.assertNotEqual(0, refused.returncode)
        self.assertIn('expected one image from this deployment inspection', refused.stderr)
        self.assertFalse(any('create' in command or 'stop' in command or 'up' in command for command in self.commands()))

        self.reset_commands()
        accepted = self.execute(TEST_PROBE_REFERENCE='provider:fixture', TEST_MOVE_ALIAS='1')
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        probes = [command for command in self.commands() if 'create' in command]
        self.assertEqual(3, len(probes))
        for probe in probes:
            self.assertIn(self.published_image, probe)
            self.assertNotIn('provider:fixture', probe)

    def test_wrong_engine_image_blocks_probes_and_mutation_until_retry(self) -> None:
        """Reject mismatched IDs before probing, then retry without manual cleanup."""
        self.enable_declared_recovery()
        result = self.execute(TEST_FAILURE='image-observation')

        self.assertNotEqual(0, result.returncode)
        self.assertIn(self.published_image, result.stderr)
        self.assertIn('unexpected_ids=', result.stderr)
        self.assertIn('Check the selected Docker context', result.stderr)
        self.assertFalse(any(word in command for command in self.commands() for word in ('create', 'stop', 'up')))
        self.assertFalse((self.run_directory() / 'inputs/image-facts.json').exists())

        retry = self.execute()

        self.assertEqual(0, retry.returncode, retry.stderr)

    def test_new_deployment_does_not_stop_any_provider(self):
        result = self.execute()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(any(('stop' in command) for command in self.commands()))

        deployment_client = next(
            command[command.index('--config') + 1]
            for command in self.commands()
            if ('compose' in command) and ('up' in command)
        )

        self.assertEqual(
            1,
            sum(
                (
                    ('compose' in command) and
                    ('config' in command) and
                    (deployment_client in command) and
                    (str(self.root / 'compose/images.yaml') in command)
                )
                for command in self.commands()
            ),
        )

    def add_missing_builds(self) -> None:
        """Two missing profiles supply three services alongside the current provider."""
        image_declarations = read_record(self.root / 'compose/images.yaml')
        service_graph = read_record(self.root / 'rendered.json')

        for missing_profile in ('reader', 'worker'):
            image_reference = f'{missing_profile}:fixture'

            image_declarations['x-build-targets'][missing_profile] = {
                'image': image_reference,
                'build': dict(self.bake_target, args={'ROLE': missing_profile}),
            }

            service_graph['services'][missing_profile] = {'image': image_reference}

        service_graph['services']['second-reader'] = service_graph['services']['reader']

        write_record(self.root / 'compose/images.yaml', image_declarations)
        write_record(self.root / 'rendered.json', service_graph)

    def test_missing_builds_are_reported_together_before_deployment_effects(self) -> None:
        """Keep a valid selection private when other profiles need a build."""
        self.add_missing_builds()
        deployment_attempt = self.execute(TEST_CONTAINERS=DEPLOYED_IDS)

        self.assertNotEqual(0, deployment_attempt.returncode)
        report = (self.run_directory() / 'logs/image-selection.log').read_text()

        self.assertIn(report, deployment_attempt.stderr)
        self.assertIn("matched_profiles=['provider']", report)
        self.assertIn("affected_services=['reader', 'second-reader']", report)
        self.assertIn("affected_services=['worker']", report)
        self.assertIn('make build DEPLOYMENT=local', report)
        self.assertEqual(1, report.count('make build '))
        deployment_inputs = self.run_directory() / 'inputs'

        self.assertFalse((deployment_inputs / 'images.override.json').exists())
        self.assertFalse((deployment_inputs / 'image-selection/deployment.json').exists())
        self.assertFalse(any((set(engine_call) & {'create', 'ps', 'stop', 'up'}) for engine_call in self.commands()))

    def test_qualification_runs_admission_on_selected_images_without_service_effects(self) -> None:
        """The normal qualification target probes real grants without touching a deployment."""
        self.command = ['make', 'qualify', 'DEPLOYMENT=local', 'DOCKER_CONTEXT=science']

        (self.root / 'Makefile').write_text('REPOSITORY_ROOT := $(CURDIR)\n'
            'include hub/bootstrap/tools/hub.mk\n')

        qualification = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n', TEST_MOVE_ALIAS='1', TEST_IMAGE_USER='1000:1001')

        self.assertEqual(0, qualification.returncode, msg=qualification.stderr)
        self.assertEqual(['projection', 'native', 'config'], (self.root / 'probes').read_text().splitlines())
        commands = self.commands()
        workers = [command for command in commands if 'create' in command]

        self.assertEqual(3, len(workers))

        qualification_run = next((self.root / 'tmp').glob('*_inspection'))
        admitted = Path(read_record(qualification_run / 'inputs/rendered.json')['configs']['provider']['file'])

        self.assertFalse(admitted.is_relative_to(self.root))
        self.assertEqual('[provider]\n', (self.root / 'probed-settings').read_text())
        self.assertFalse(admitted.exists())

        for worker in workers:
            self.assertIn(qualification_run.name + '.in-progress', worker[worker.index('--label') + 1])
            self.assertIn(self.published_image, worker)
            self.assertEqual('none', worker[worker.index('--network') + 1])
            self.assertEqual('1000:1001', worker[worker.index('--user') + 1])

        self.assertIn(f'type=bind,src={admitted},dst=/config.toml,readonly', workers[2])

        for probe_name in ('projection', 'native'):
            captured_request = (qualification_run / f'inputs/{probe_name}.json').read_bytes()

            self.assertEqual(captured_request, (self.root / f'{probe_name}.received').read_bytes())

        self.assertFalse(
            any(
                (
                    ('stop' in command) or
                    (('compose' in command) and
                    any(
                        (action in command)
                        for action in ('ps', 'up', 'down')
                    ))
                )
                for command in commands
            )
        )

        self.assertFalse(any((self.root / 'engine-workers').glob('*.json')))
        receipt = read_record(qualification_run / 'deployment.json')

        self.assertEqual('qualify', receipt['operation'])
        self.assertTrue(receipt['admitted'])
        self.assertFalse(receipt['mutation_attempted'])
        self.assertFalse((qualification_run / 'inputs/intent.override.json').exists())

    def test_capacity_refuses_privileged_image_users_before_worker_creation(self) -> None:
        """A non-root UID alone does not exclude root group membership."""

        for image_user in ('0:1000', '1000:0'):
            with self.subTest(image_user=image_user):
                admission_result = self.execute(TEST_IMAGE_USER=image_user)

                self.assertNotEqual(0, admission_result.returncode)
                self.assertIn('non-root numeric UID:GID', admission_result.stderr)
                self.assertFalse(any(('create' in engine_call) for engine_call in self.commands()))

    def test_successful_client_cannot_admit_a_failed_configuration_worker(self) -> None:
        """A configuration probe has no reply body to contradict false client success."""
        admission_result = self.execute(TEST_FAILURE='client-success')
        configuration_worker = read_record(self.run_directory() / 'deployment.json')['workers'][-1]

        self.assertEqual(0, configuration_worker['client_exit_status'])
        self.assertEqual(23, configuration_worker['container_exit_status'])
        self.assertNotEqual(0, admission_result.returncode, admission_result.stderr)
        self.assertIn('logs/config.stderr', admission_result.stderr)
        self.assertIn('status 23 despite client status 0', admission_result.stderr)
        self.assertIn(Path(configuration_worker['logs']).name, admission_result.stderr)
        self.assertFalse(any((('up' in engine_call) or ('stop' in engine_call)) for engine_call in self.commands()))
        self.assertFalse(any((self.root / 'engine-workers').glob('*.json')))

    def test_truncated_probe_output_cannot_admit_services_even_when_attachment_succeeds(self) -> None:
        """A successful client exit can hide a short write to either file."""

        for (probe_name, output_stream) in (('projection', 'stdout'), ('config', 'stderr')):
            with self.subTest(probe_name=probe_name, output_stream=output_stream):
                admission_result = self.execute(TEST_FAILURE=f'excess-{output_stream}')
                probe_log = f'logs/{probe_name}.{output_stream}'

                self.assertNotEqual(0, admission_result.returncode)
                self.assertIn(probe_log, admission_result.stderr)
                self.assertIn('256 KiB', admission_result.stderr)
                self.assertEqual(256 * 1024, (self.run_directory() / probe_log).stat().st_size)
                self.assertFalse(any((('up' in engine_call) or ('stop' in engine_call)) for engine_call in self.commands()))
                self.assertFalse(any((self.root / 'engine-workers').glob('*.json')))

    def test_failed_capacity_or_config_never_reaches_inventory_or_mutation(self) -> None:
        self.enable_declared_recovery()

        for (operation_name, failure_phase) in product(('up', 'qualify'), ('create', 'projection', 'native', 'config', 'startup')):
            with self.subTest(operation=operation_name, failure_phase=failure_phase):
                self.command[2] = operation_name

                self.reset_commands()
                command_result = self.execute(TEST_FAILURE=failure_phase)

                self.assertEqual(23, command_result.returncode, command_result.stderr)
                self.assertIn('.failed (retained evidence', command_result.stderr)
                self.assertNotIn('private input', command_result.stderr)
                probe_name = {'create': 'projection', 'startup': 'startup-0'}.get(failure_phase, failure_phase)

                self.assertIn(f'logs/{probe_name}.stderr', command_result.stderr)

                self.assertFalse(
                    any(
                        (
                            (('compose' in command) and ('ps' in command)) or
                            any(
                                (word in command)
                                for word in ('stop', 'up')
                            )
                        )
                        for command in self.commands()
                    )
                )

        failed_runs = self.deployment_runs() + list((self.root / 'tmp').glob('*_inspection*'))

        for run in failed_runs:
            self.assertFalse((run / 'logs/containers.after.jsonl').exists())

        self.assertTrue(all(path.name.endswith('.failed') for path in failed_runs))
        store = Path(self.environment['XDG_DATA_HOME']) / 'hub/configurations'

        self.assertEqual([], list(store.iterdir()))

    def test_unadmitted_preflight_container_stays_unfinished(self) -> None:
        """A mismatched private CID cannot establish container ownership."""
        command_result = self.execute(TEST_FAILURE='malformed')

        self.assertNotEqual(0, command_result.returncode)
        self.assertFalse(any((word in command) for command in self.commands() for word in ('start', 'stop', 'up')))
        unfinished_run = self.run_directory()

        staged = Path(read_record(unfinished_run / 'inputs/rendered.json')['configs']['provider']['file'])

        self.assertTrue(staged.is_file())
        self.assertTrue(unfinished_run.name.endswith('.in-progress'))
        self.assertFalse((unfinished_run / 'logs/containers.after.jsonl').exists())

    def test_worker_without_provider_and_multiple_providers_are_refused(self):
        for containers in (f'{WORKER_ID}\n', f'{PROVIDER_ID}\n' + '3' * 64 + '\n'):
            with self.subTest(containers=containers):
                self.reset_commands()
                result = self.execute(TEST_CONTAINERS=containers)

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(any((word in command) for command in self.commands() for word in ('stop', 'up')))

    def test_undeclared_service_blocks_changes_before_provider_retirement(self) -> None:
        """An unrecognized project member can still depend on the running provider."""
        extra = '3' * 64
        roles = json.loads(self.environment['TEST_ROLES']) | {extra: 'former-runner'}

        for action in ('up', 'down'):
            with self.subTest(action=action):
                self.command[2] = action

                self.reset_commands()
                result = self.execute(TEST_CONTAINERS=DEPLOYED_IDS + extra + '\n', TEST_ROLES=json.dumps(roles))

                self.assertNotEqual(0, result.returncode)
                self.assertIn('former-runner', result.stderr)
                self.assertFalse(any((set(command) & {'stop', 'up', 'down'}) for command in self.commands()))

    def test_failed_planning_cannot_authorize_service_changes(self) -> None:
        """A failed comparison, incomplete inventory or unknown state cannot justify a restart."""
        self.enable_declared_recovery()

        for (operation, failure, diagnostic) in (
            ('up', 'lost-startup-plan', 'startup-plan.json'),
            ('down', 'missing-container', 'complete engine inventory'),
            ('down', 'unknown-state', 'boolean running state'),
        ):
            with self.subTest(operation=operation, failure=failure):
                self.command[2] = operation

                self.reset_commands()
                result = self.execute(TEST_FAILURE=failure)

                self.assertNotEqual(0, result.returncode)
                self.assertIn(diagnostic, result.stderr)
                store = Path(self.environment['XDG_DATA_HOME']) / 'hub/configurations'

                self.assertEqual([], list(store.iterdir()))

                self.assertFalse(
                    any(
                        (word in command)
                        for command in self.commands()
                        for word in ('stop', 'up', 'down')
                    )
                )

                self.assertEqual('failure', read_record(self.run_directory() / 'deployment.json')['outcome'])

    def test_failed_retirement_or_mutation_is_not_declared_settled(self) -> None:
        self.enable_declared_recovery()

        for (failure_phase, diagnostic_log) in (('stop', 'stop.log'), ('compose', 'up.log')):
            with self.subTest(failure_phase=failure_phase):
                command_result = self.execute(TEST_FAILURE=failure_phase)

                self.assertEqual(7, command_result.returncode, command_result.stderr)
                self.assertIn(f'logs/{diagnostic_log}', command_result.stderr)

        self.assertTrue(self.run_directory().name.endswith('.in-progress'))

        for run in self.deployment_runs():
            self.assertFalse((run / 'logs/containers.after.jsonl').exists())
            self.assertFalse((run / 'logs/up.exit-status').exists())

    def test_confirmed_stop_with_rejected_exit_stays_failed_without_changing_workers(self) -> None:
        """A completed stop does not admit an unclean SDK exit for deployment."""

        for refusal_inputs in (
            {'TEST_FAILURE': 'state-inspect'},
            {'TEST_STATE': json.dumps({'Running': True, 'ExitCode': 0})},
            {'TEST_STATE': json.dumps({'Running': False, 'ExitCode': 137})},
            {'TEST_STATE': json.dumps({'Running': False, 'OOMKilled': True, 'ExitCode': 0})},
            {'TEST_STATE': json.dumps({'Running': False, 'ExitCode': False})},
        ):
            with self.subTest(refusal_inputs=refusal_inputs):
                self.reset_commands()
                (self.root / 'provider.stopped').unlink(missing_ok=True)
                command_result = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n', **refusal_inputs)

                self.assertNotEqual(0, command_result.returncode)

                if refusal_inputs.get('TEST_FAILURE') == 'state-inspect':
                    self.assertIn('logs/state.log', command_result.stderr)

                self.assertTrue(any(('stop' in command) for command in self.commands()))
                self.assertFalse(any(('up' in command) for command in self.commands()))
                failed_run = self.run_directory()

                self.assertTrue(failed_run.name.endswith('.failed'), failed_run)
                failure_record = read_record(failed_run / 'deployment.json')

                self.assertEqual('failure', failure_record['outcome'])
                self.assertEqual(command_result.returncode, failure_record['exit_status'])
                self.assertFalse((failed_run / 'logs/up.exit-status').exists())

    def test_busy_checkout_refuses_before_allocating_a_run(self):
        retained_before = set((self.root / 'tmp').iterdir())
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)

        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.execute()

            self.assertEqual(75, result.returncode, result.stderr)
            self.assertEqual(retained_before, set((self.root / 'tmp').iterdir()))
            self.assertEqual([], self.commands())
        finally:
            os.close(descriptor)

    def test_repeated_cancellation_waits_for_child_cleanup_and_keeps_lease(self):
        report_lock = observe_report_lease(self.environment)

        with subprocess.Popen(
            self.command,
            cwd=self.root,
            env=self.environment | {'TEST_FAILURE': 'held'},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        ) as process:
            try:
                self.wait_for('ready', process)
                process.send_signal(signal.SIGTERM)
                self.wait_for('cleanup', process)

                for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                    process.send_signal(signum)

                self.assertIsNone(process.poll())
                run = self.run_directory()

                staged = Path(read_record(run / 'inputs/rendered.json')['configs']['provider']['file'])

                self.assertTrue(staged.is_file())
                self.assertTrue(run.name.endswith('.in-progress'))
                self.assertTrue(any((self.root / 'engine-workers').glob('*.json')))
                self.assertFalse((run / 'deployment.json').exists())
                contender = self.execute()

                self.assertEqual(75, contender.returncode, contender.stderr)
            finally:
                (self.root / 'release').touch()
                (_, diagnostics) = process.communicate(timeout=10)

            self.assertIn(process.returncode, (129, 130, 143), diagnostics)
            self.assertEqual('0\n', report_lock.read_text(), diagnostics)

        run = self.run_directory()

        self.assertTrue(run.name.endswith('.failed'), run)
        self.assertFalse(staged.exists())
        self.assertFalse(any((self.root / 'engine-workers').glob('*.json')))
        self.assertTrue(json.loads((run / 'deployment.json').read_text())['logs_collected'])
        self.assertEqual(process.returncode, json.loads((run / 'deployment.json').read_text())['exit_status'])
        self.assertFalse(any(('up' in command) for command in self.commands()))

    def test_down_confirms_provider_exit_and_preserves_volumes(self) -> None:
        self.command[2] = 'down'
        result = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n')

        self.assertEqual(0, result.returncode, result.stderr)
        commands = self.commands()

        self.assertFalse((self.root / 'probes').exists())
        self.assertEqual('down', next(command for command in commands if 'down' in command)[-1])
        self.assertFalse(any(('--volumes' in command) for command in commands))

        self.assertLess(
            next(
                index
                for (index, command) in enumerate(commands)
                if 'stop' in command
            ),
            next(
                index
                for (index, command) in enumerate(commands)
                if 'down' in command
            ),
        )

        self.assertEqual([PROVIDER_ID], [item['id'] for item in self.container_snapshot('before')])
        self.assertEqual([], self.container_snapshot('after'))
        self.assertEqual('success', json.loads((self.run_directory() / 'deployment.json').read_text())['outcome'])
        self.assertFalse((self.root / 'after-owner').exists())

    def test_after_snapshot_failure_preserves_successful_compose_and_partial_evidence(self) -> None:
        """Readback failure keeps its partial log and the already-settled mutation."""
        result = self.execute(TEST_FAILURE='after-inspect', TEST_CONTAINERS=f'{PROVIDER_ID}\n')

        self.assertEqual(7, result.returncode, result.stderr)
        self.assertIn('Compose up completed.', result.stderr)
        self.assertIn('logs/containers.after.inspect.log', result.stderr)
        run = self.run_directory()

        self.assertTrue(run.name.endswith('.failed'))
        self.assertEqual('0\n', (run / 'logs/up.exit-status').read_text())
        self.assertEqual(7, json.loads((run / 'deployment.json').read_text())['exit_status'])
        self.assertEqual(1, sum(('up' in command) for command in self.commands()))
        self.assertEqual([PROVIDER_ID], [item['id'] for item in self.container_snapshot('before')])
        self.assertFalse((run / 'logs/containers.after.jsonl').exists())
        self.assertIn(PROVIDER_ID, (run / 'logs/containers.after.jsonl.partial').read_text())
        self.assertIn('cannot finish', (run / 'logs/containers.after.inspect.log').read_text())

    def test_up_reports_lost_or_exited_services_after_compose_acknowledgement(self) -> None:
        """Complete Docker observations may still describe a failed deployment."""
        for inventory, fault in (('', ''), (WORKER_ID + '\n', ''), (DEPLOYED_IDS, 'after-exit')):
            with self.subTest(inventory=inventory, fault=fault):
                self.reset_commands()
                (self.root / 'compose.completed').unlink(missing_ok=True)
                result = self.execute(TEST_AFTER_CONTAINERS=inventory, TEST_FAILURE=fault)

                self.assertNotEqual(0, result.returncode)
                self.assertIn('Compose up completed.', result.stderr)
                self.assertIn('admitted deployment', result.stderr)
                self.assertTrue(read_record(self.run_directory() / 'deployment.json')['compose_completed'])
                self.assertEqual(inventory.splitlines(), [item['id'] for item in self.container_snapshot('after')])

    def test_after_refuses_another_checkout_and_retained_declared_services(self) -> None:
        """A complete inventory must establish the intended effect in this checkout."""
        for operation, fault, explanation in (
            ('up', 'after-foreign', 'another checkout'),
            ('down', 'down-retained', 'still present'),
        ):
            with self.subTest(operation=operation):
                self.reset_commands()
                (self.root / 'compose.completed').unlink(missing_ok=True)
                self.command[2] = operation
                result = self.execute(TEST_FAILURE=fault, TEST_CONTAINERS=DEPLOYED_IDS)

                self.assertNotEqual(0, result.returncode)
                self.assertIn(explanation, result.stderr)
                self.assertIn(f'Compose {operation} completed.', result.stderr)
                self.assertTrue(read_record(self.run_directory() / 'deployment.json')['compose_completed'])
                self.assertEqual(2, len(self.container_snapshot('after')))

    def test_incomplete_readback_keeps_compose_success_and_partial_snapshot(self) -> None:
        """A successful inspect exit alone cannot prove post-apply membership."""
        result = self.execute(TEST_FAILURE='after-incomplete', TEST_CONTAINERS=DEPLOYED_IDS)

        self.assertNotEqual(0, result.returncode)
        self.assertIn('complete engine inventory', result.stderr)
        self.assertIn('Compose up completed.', result.stderr)
        run = self.run_directory()

        self.assertTrue(read_record(run / 'deployment.json')['compose_completed'])
        self.assertFalse((run / 'logs/containers.after.jsonl').exists())
        self.assertTrue((run / 'logs/containers.after.jsonl.partial').exists())

    def test_down_refuses_missing_provider_and_unconfirmed_exit(self):
        self.command[2] = 'down'

        for values in (
            {'TEST_CONTAINERS': f'{WORKER_ID}\n'},
            {'TEST_CONTAINERS': f'{PROVIDER_ID}\n', 'TEST_STATE': '{"Running":false,"ExitCode":1}'},
        ):
            with self.subTest(values=values):
                self.reset_commands()
                result = self.execute(**values)

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(any(('down' in command) for command in self.commands()))

    def test_foreign_project_is_refused_before_stop(self):
        result = self.execute(TEST_CONTAINERS=f'{PROVIDER_ID}\n', TEST_PROJECT='other')

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(any(('stop' in command) for command in self.commands()))
        self.assertTrue(self.run_directory().name.endswith('.failed'))

    def test_client_cleanup_failure_preserves_successful_compose_outcome(self):
        try:
            result = self.execute(TEST_FAILURE='cleanup')

            self.assertEqual(9, result.returncode, result.stderr)
            run = self.run_directory()

            self.assertTrue(run.name.endswith('.failed'))
            self.assertEqual('0\n', (run / 'logs/up.exit-status').read_text())
            self.assertEqual(9, json.loads((run / 'deployment.json').read_text())['exit_status'])
        finally:
            cleanup_path = self.root / 'cleanup-path'

            if cleanup_path.exists():
                shutil.rmtree(cleanup_path.read_text())

    def wait_for(self, filename, process):
        deadline = time.monotonic() + 10

        while not (self.root / filename).exists():
            if (process.poll() is not None) or (time.monotonic() > deadline):
                self.fail(f'Deployment did not reach {filename=}; {process.returncode=}')

            time.sleep(0.01)

    def test_git_environment_cannot_select_a_different_checkout(self):
        result = self.execute(GIT_DIR='/foreign', GIT_WORK_TREE='/foreign', GIT_CONFIG_COUNT='1')

        self.assertEqual(0, result.returncode, result.stderr)
        request = json.loads((self.run_directory() / 'inputs/request.json').read_text())

        self.assertEqual('0' * 40, request['revision'])

    def test_missing_external_volume_refuses_before_worker_creation(self):
        result = self.execute(TEST_FAILURE='volume')

        self.assertEqual(7, result.returncode, result.stderr)
        self.assertEqual(['projection', 'native'], (self.root / 'probes').read_text().splitlines())
        self.assertTrue(self.run_directory().name.endswith('.failed'))

        self.assertFalse(
            any(
                ((('compose' in command) and ('ps' in command)) or
                any(
                    (word in command)
                    for word in ('stop', 'up')
                ))
                for command in self.commands()
            )
        )

        inspection = next(command for command in self.commands() if 'volume' in command)

        self.assertEqual('missing-checkpoint', inspection[-1])
