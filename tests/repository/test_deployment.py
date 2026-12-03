"""The shared deployment owner retains evidence and joins actual child cleanup."""

from tools.container_guard import require_container

require_container()

import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='mol-deployment-')

        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

        bundle = self.root / 'make/bootstrap/acquisition'

        (bundle / 'tools').mkdir(parents=True)

        for name in ('deployment.sh', 'deployment.py', 'work.py', 'inference_native.sh'):
            shutil.copyfile(ROOT / 'host/tools' / name, bundle / 'tools' / name)

        shutil.copyfile(ROOT / 'operations/docker/docker_client.sh', bundle / 'tools/docker_client.sh')
        verifier = bundle / 'acquisition_tool/source_update.py'

        verifier.parent.mkdir()
        verifier.write_text('')
        (self.root / 'deployments').mkdir()
        adapter = self.root / 'make/deploy.sh'

        adapter.write_text(r'''#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$root/make/bootstrap/acquisition/tools/deployment.sh"
deployment_compose_argv() { printf 'compose\0--project-directory\0%s\0' "$1" > "$3"; }
deployment_admit() {
    [[ ! -v GIT_DIR && ! -v GIT_WORK_TREE && ! -v GIT_CONFIG_COUNT ]]
    for name in projection native config; do : > "$3/inputs/$name.volumes"; done
    if [[ ${TEST_FAILURE-} == volume ]]; then printf 'missing-checkpoint\0' > "$3/inputs/config.volumes"; fi
    deployment_probe projection
    deployment_probe native
    deployment_probe config
}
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
                    'image': 'worker:fixture',
                    'command': ['--source-cache', '--scratch', '/scratch', '--', 'worker'],
                },
            },
        }

        (self.root / 'rendered.json').write_text(json.dumps(rendered))
        (self.root / 'bin').mkdir()

        for name in ('git', 'docker', 'rm'):
            (self.root / 'bin' / name).symlink_to(ROOT / 'tests/repository/fixtures/deployment_engine.py')

        (bundle / 'tools/deployment_probe.sh').write_text(r'''set -euo pipefail
name=${3##*/}
printf '%s\n' "$name" >> "$TEST_ROOT/probes"
if [[ ${TEST_FAILURE-} == held && $name == projection ]]; then
    trap 'trap "" HUP INT TERM; touch "$TEST_ROOT/cleanup"; while [[ ! -f $TEST_ROOT/release ]]; do sleep .01; done; printf "retired\n" > "$4"; exit 143' TERM
    touch "$TEST_ROOT/ready"
    while :; do sleep .01; done
fi
if [[ ${TEST_FAILURE-} == unknown ]]; then exit 23; fi
if [[ ${TEST_FAILURE-} == malformed ]]; then printf 'bad\n' > "$4"; exit 0; fi
printf 'retired\n' > "$4"
if [[ ${TEST_FAILURE-} == "$name" ]]; then exit 23; fi
if [[ ${TEST_FAILURE-} == null && $name == projection ]]; then printf 'null\n'; exit 0; fi
case $name in
projection) printf '%s\n' '{"service":"input-worker","retained_bytes":64,"working_bytes":64}' ;;
native) printf 'true\n' ;;
esac
''')

        self.environment = dict(
            os.environ,
            TEST_ROOT=str(self.root),
            PATH=str(self.root / 'bin') + os.pathsep + os.environ['PATH']
        )

        self.command = ['bash', str(self.root / 'make/deploy.sh'), 'up', 'unix:///fixture.sock', 'local']

    def execute(self, **changes):
        return subprocess.run(
            self.command,
            cwd=self.root,
            env=self.environment | changes,
            capture_output=True,
            text=True,
            timeout=20
        )

    def commands(self):
        return [json.loads(line) for line in (self.root / 'commands.jsonl').read_text().splitlines()]

    def run_directory(self):
        return next(path for path in (self.root / 'tmp').iterdir() if path.is_dir())

    def test_up_preserves_exact_start_options_and_terminal_receipt(self):
        result = self.execute(TEST_CONTAINERS='provider\n')

        self.assertEqual(0, result.returncode, result.stderr)
        commands = self.commands()
        stop = next(command for command in commands if 'stop' in command)

        self.assertEqual(['--signal', 'SIGTERM', '--timeout', '-1', 'provider'], stop[stop.index('stop') + 1 :])

        self.assertEqual(
            ['-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150'],
            commands[-1][commands[-1].index('up') + 1 :],
        )

        self.assertEqual(['projection', 'native', 'config'], (self.root / 'probes').read_text().splitlines())
        self.assertEqual('success', json.loads((self.run_directory() / 'deployment.json').read_text())['outcome'])
        self.assertFalse((self.root / 'after-owner').exists())

    def test_new_deployment_does_not_stop_any_provider(self):
        result = self.execute()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(any(('stop' in command) for command in self.commands()))

    def test_failed_capacity_or_config_never_reaches_inventory_or_mutation(self):
        for failure in ('projection', 'native', 'config'):
            with self.subTest(failure=failure):
                (self.root / 'commands.jsonl').unlink(missing_ok=True)
                result = self.execute(TEST_FAILURE=failure)

                self.assertEqual(23, result.returncode, result.stderr)
                self.assertFalse(any((word in command) for command in self.commands() for word in ('ps', 'stop', 'up')))

        self.assertTrue(all(path.name.endswith('.failed') for path in (self.root / 'tmp').iterdir() if path.is_dir()))

    def test_unretired_or_malformed_preflight_stays_unfinished(self):
        for failure in ('unknown', 'malformed'):
            with self.subTest(failure=failure):
                result = self.execute(TEST_FAILURE=failure)

                self.assertNotEqual(0, result.returncode)

        self.assertTrue(
            all(
                path.name.endswith('.in-progress')
                for path in (self.root / 'tmp').iterdir()
                if path.is_dir()
            )
        )

    def test_worker_without_provider_and_multiple_providers_are_refused(self):
        for containers in (
            'worker\n',
            'first\n'
            'second\n'
        ):
            with self.subTest(containers=containers):
                (self.root / 'commands.jsonl').unlink(missing_ok=True)
                result = self.execute(TEST_CONTAINERS=containers)

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(any((word in command) for command in self.commands() for word in ('stop', 'up')))

    def test_failed_retirement_or_mutation_is_not_declared_settled(self):
        for failure in ('stop', 'state-inspect', 'compose'):
            with self.subTest(failure=failure):
                result = self.execute(TEST_FAILURE=failure, TEST_CONTAINERS='provider\n')

                self.assertEqual(7, result.returncode, result.stderr)

        self.assertTrue(
            all(
                path.name.endswith('.in-progress')
                for path in (self.root / 'tmp').iterdir()
                if path.is_dir()
            )
        )

    def test_unconfirmed_provider_exit_blocks_worker_change(self):
        for state in ({'Running': True, 'ExitCode': 0}, {'Running': False, 'ExitCode': 137}):
            with self.subTest(state=state):
                (self.root / 'commands.jsonl').unlink(missing_ok=True)
                result = self.execute(TEST_STATE=json.dumps(state), TEST_CONTAINERS='provider\n')

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(any(('up' in command) for command in self.commands()))

    def test_busy_checkout_refuses_before_allocating_a_run(self):
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)

        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.execute()

            self.assertEqual(75, result.returncode, result.stderr)
            self.assertFalse((self.root / 'tmp').exists())
        finally:
            os.close(descriptor)

    def test_repeated_cancellation_waits_for_child_cleanup_and_keeps_lease(self):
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

                self.assertTrue(run.name.endswith('.in-progress'))
                self.assertFalse((run / 'logs/projection.retired').exists())
                contender = self.execute()

                self.assertEqual(75, contender.returncode, contender.stderr)
            finally:
                (self.root / 'release').touch()
                (_, diagnostics) = process.communicate(timeout=10)

            self.assertIn(process.returncode, (129, 130, 143), diagnostics)

        run = self.run_directory()

        self.assertTrue(run.name.endswith('.failed'), run)
        self.assertEqual(b'retired\n', (run / 'logs/projection.retired').read_bytes())
        self.assertEqual(process.returncode, json.loads((run / 'deployment.json').read_text())['exit_status'])
        self.assertFalse(any(('up' in command) for command in self.commands()))

    def test_down_confirms_provider_exit_and_preserves_volumes(self):
        self.command[2] = 'down'
        result = self.execute(TEST_CONTAINERS='provider\n')

        self.assertEqual(0, result.returncode, result.stderr)
        commands = self.commands()

        self.assertFalse((self.root / 'probes').exists())
        self.assertEqual('down', commands[-1][-1])
        self.assertFalse(any(('--volumes' in command) for command in commands))
        self.assertLess(next(index for (index, command) in enumerate(commands) if 'stop' in command), len(commands) - 1)
        self.assertEqual('success', json.loads((self.run_directory() / 'deployment.json').read_text())['outcome'])
        self.assertFalse((self.root / 'after-owner').exists())

    def test_down_refuses_missing_provider_and_unconfirmed_exit(self):
        self.command[2] = 'down'

        for values in (
            {'TEST_CONTAINERS': 'worker\n'},
            {'TEST_CONTAINERS': 'provider\n', 'TEST_STATE': '{"Running":false,"ExitCode":1}'},
        ):
            with self.subTest(values=values):
                (self.root / 'commands.jsonl').unlink(missing_ok=True)
                result = self.execute(**values)

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(any(('down' in command) for command in self.commands()))

    def test_foreign_project_is_refused_before_stop(self):
        result = self.execute(TEST_CONTAINERS='provider\n', TEST_PROJECT='other')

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
        self.assertFalse(any(word in command for command in self.commands() for word in ('ps', 'stop', 'up')))
        inspection = next(command for command in self.commands() if 'volume' in command)
        self.assertEqual('missing-checkpoint', inspection[-1])
