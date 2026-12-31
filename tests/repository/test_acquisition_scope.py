#!/usr/bin/env python3
"""Exercise the real acquisition scope through fake engine and mapping ports."""

from tools.container_guard import require_container

require_container()

import json
import os
import pathlib
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


class AcquisitionScopeTests(unittest.TestCase):
    def stage_acquisition_source(self, directory):
        repository = pathlib.Path(__file__).resolve().parents[2]
        bundle = directory / 'acquisition'

        shutil.copytree(repository / 'packages/acquisition/acquisition_tool', bundle / 'acquisition_tool')
        shutil.copytree(repository / 'packages/acquisition/compose', bundle / 'compose')

        for owner in ('tools', 'hub'):
            shutil.copytree(repository / 'host' / owner, bundle / owner)

        return bundle

    def run_mapping(self, body):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        binary = root / 'bin'

        binary.mkdir()
        actor = pathlib.Path(__file__).resolve().parent / 'fixtures/acquisition_engine.sh'

        (binary / 'python3').symlink_to(actor)

        script = (
            r'''
set -euo pipefail
unset _acq_active _acq_endpoint NMR_SELECTED_DOCKER_ENDPOINT
source "$ACQUISITION_SOURCE_ROOT/acquisition_tool/owner.sh"
'''
            + body
        )

        environment = {
            **os.environ,
            'PATH': f'{binary}:{os.environ["PATH"]}',
            'ENGINE_STATE': str(root),
            'IDENTITY_RECEIPT': 'exact',
            'IDENTITY_OUTPUT': '17 19\n',
            'IDENTITY_STATUS': '0',
            'IDENTITY_DIAGNOSTIC': '',
            'ACQUISITION_SOURCE_ROOT': str(self.stage_acquisition_source(directory=root)),
        }

        mapping_process = subprocess.Popen(
            ['bash', '-c', script],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        def stop():
            if mapping_process.poll() is None:
                os.killpg(mapping_process.pid, signal.SIGKILL)
                mapping_process.communicate()

        self.addCleanup(stop)
        (stdout, stderr) = mapping_process.communicate(timeout=20)

        return (mapping_process.returncode, stdout, stderr, root)

    @staticmethod
    def _owner_projection(engine_endpoint: str, *, host_uid: int, host_gid: int) -> list[str]:
        return [
            '--endpoint',
            engine_endpoint,
            '--image',
            'fixture:identity',
            '--interpreter',
            '/usr/local/bin/python3',
            '--user-uid',
            '0',
            '--user-gid',
            '0',
            '--memory-bytes',
            '67108864',
            '--pids-limit',
            '16',
            '--nano-cpus',
            '1000000000',
            '--map',
            'uid',
            'inverse',
            str(host_uid),
            '--map',
            'gid',
            'inverse',
            str(host_gid),
            '--retired-receipt',
        ]

    def test_mapping_uses_native_or_explicit_host_owner_pair(self):
        (status, stdout, stderr, root) = self.run_mapping(
            r'''
NMR_SELECTED_DOCKER_ENDPOINT=unix:///selected.sock
uid=unchanged gid=unchanged
acquisition_map_owner uid gid fixture:identity
printf '%s %s\n' "$uid" "$gid"
acquisition_map_owner uid gid fixture:identity 1007 2009
printf '%s %s\n' "$uid" "$gid"
'''
        )

        self.assertEqual(0, status, msg=stderr)

        self.assertEqual(
            b'17 19\n' * 2,
            stdout,
        )

        self.assertEqual(
            self._owner_projection('unix:///selected.sock', host_uid=os.geteuid(), host_gid=os.getegid()) +
            self._owner_projection('unix:///selected.sock', host_uid=1007, host_gid=2009),
            (root / 'identity-arguments').read_text().splitlines(),
        )

    def test_generalized_projection_preserves_order_policy_and_retirement(self):
        (status, stdout, stderr, root) = self.run_mapping(
            r'''
export IDENTITY_OUTPUT=$'17 19 23 29\n'
values=(unchanged)
acquisition_project_ids values 4 unix:///selected.sock fixture:identity "$ENGINE_STATE/retired" \
    --interpreter /usr/local/bin/python3 --user-uid 0 --user-gid 0 --userns host \
    --memory-bytes 67108864 --pids-limit 8 --nano-cpus 250000000 \
    --map uid forward 1007 --map gid inverse 2009 --map uid inverse 0 --map gid forward 0
printf '%s\n' "${values[*]}"
'''
        )

        self.assertEqual(0, status, msg=stderr)
        self.assertEqual(b'17 19 23 29\n', stdout)
        self.assertEqual('retired\n', (root / 'retired').read_text())
        arguments = (root / 'identity-arguments').read_text().splitlines()

        self.assertEqual(
            [
                '--endpoint',
                'unix:///selected.sock',
                '--image',
                'fixture:identity',
                '--interpreter',
                '/usr/local/bin/python3',
                '--user-uid',
                '0',
                '--user-gid',
                '0',
                '--userns',
                'host',
                '--memory-bytes',
                '67108864',
                '--pids-limit',
                '8',
                '--nano-cpus',
                '250000000',
                '--map',
                'uid',
                'forward',
                '1007',
                '--map',
                'gid',
                'inverse',
                '2009',
                '--map',
                'uid',
                'inverse',
                '0',
                '--map',
                'gid',
                'forward',
                '0',
                '--retired-receipt',
            ],
            arguments,
        )

    def test_generalized_projection_rejects_malformed_output_without_replacing_values(self):
        for output in (
            '',
            '17 19',
            '17 19\n',
            '17 19 23 29 31\n',
            '17 19 23 29',
            '17 19 23 29\n'
            'extra\n',
            '017 19 23 29\n',
            '17 19 23 4294967295\n',
            '17 19 23 -1\n',
            '17 19 23 29 \n',
            '17  19 23 29\n',
        ):
            with self.subTest(output=output):
                # Shell quoting keeps the scenario bytes literal, including newlines.
                literal = "'" + output.replace("'", "'\\''") + "'"

                (status, stdout, stderr, root) = self.run_mapping(
                    r'''
export IDENTITY_OUTPUT='''
                    + literal
                    + r'''
values=(unchanged retained)
status=0
acquisition_project_ids values 4 unix:///selected.sock fixture:identity "$ENGINE_STATE/retired" \
    --map uid forward 1007 || status=$?
printf '%s %s\n' "$status" "${values[*]}"
'''
                )

                self.assertEqual(0, status, msg=stderr)
                self.assertEqual(b'2 unchanged retained\n', stdout)
                self.assertEqual('retired\n', (root / 'retired').read_text())
                self.assertIn(b'canonical Linux IDs', stderr)

    def test_generalized_projection_rejects_reserved_output_names_before_dispatch(self):
        for name in ('_acq_project_candidates', '_acq_project_output', 'inference_retirement_confirmed'):
            with self.subTest(name=name):
                (status, stdout, stderr, root) = self.run_mapping(
                    f'{name}=(unchanged)\n'
                    + f'acquisition_project_ids {name} 4 unix:///selected.sock fixture:identity "" --map uid forward 0\n'
                )

                self.assertEqual(2, status, msg=stderr)
                self.assertEqual(b'', stdout)
                self.assertIn(b'reserved', stderr)
                self.assertFalse((root / 'identity-arguments').exists())

    def test_generalized_projection_requires_success_and_exact_retirement(self):
        for (receipt, identity_probe_status, expected_exit_status) in (
            ('exact', 2, 2),
            ('exact', 129, 129),
            ('exact', 130, 130),
            ('exact', 143, 143),
            ('absent', 0, 2),
            ('malformed', 0, 2),
            ('absent', 130, 2),
        ):
            with self.subTest(receipt=receipt, identity_probe_status=identity_probe_status):
                (status, stdout, stderr, root) = self.run_mapping(
                    f'export IDENTITY_RECEIPT={receipt} IDENTITY_STATUS={identity_probe_status}\n'
                    + r'''
export IDENTITY_DIAGNOSTIC='original probe failure'
values=(unchanged retained)
status=0
acquisition_project_ids values 4 unix:///selected.sock fixture:identity "$ENGINE_STATE/retired" \
    --map uid forward 1007 || status=$?
printf '%s %s\n' "$status" "${values[*]}"
'''
                )

                self.assertEqual(0, status, msg=stderr)
                self.assertEqual(f'{expected_exit_status} unchanged retained\n'.encode(), stdout)
                self.assertEqual(receipt == 'exact', (root / 'retired').exists())
                self.assertIn(b'original probe failure', stderr)

    def test_invalid_mapping_arguments_do_not_probe_or_replace_outputs(self):
        for arguments in (
            '',
            'uid',
            'uid gid',
            'uid gid fixture:image 1007',
            'uid gid fixture:image 1007 2009 extra',
            'uid gid fixture:image "" 2009',
            'uid gid fixture:image 1007 ""',
        ):
            with self.subTest(arguments=arguments):
                (status, stdout, stderr, root) = self.run_mapping(
                    r'''
NMR_SELECTED_DOCKER_ENDPOINT=unix:///selected.sock
uid=unchanged gid=unchanged
status=0
acquisition_map_owner '''
                    + arguments
                    + r''' || status=$?
printf '%s %s %s\n' "$status" "$uid" "$gid"
'''
                )

                self.assertEqual(0, status, msg=stderr)
                self.assertEqual(b'2 unchanged unchanged\n', stdout)
                self.assertFalse((root / 'identity-arguments').exists())
                self.assertNotIn(b'unbound variable', stderr)

    def test_mapping_uses_active_scope_endpoint_and_current_standalone_selection(self):
        (status, stdout, stderr, root) = self.run_mapping(
            r'''
NMR_SELECTED_DOCKER_ENDPOINT=unix:///standalone-a.sock
mapped() { acquisition_map_owner uid gid fixture:identity 1007 2009; }
acquisition_scope --endpoint unix:///scope.sock --bootstrap-image fixture:bootstrap -- mapped
[[ $_acq_active == false && $_acq_endpoint == unix:///scope.sock ]]
NMR_SELECTED_DOCKER_ENDPOINT=unix:///standalone-b.sock
acquisition_map_owner uid gid fixture:identity 1007 2009
printf '%s %s\n' "$uid" "$gid"
'''
        )

        self.assertEqual(0, status, msg=stderr)
        self.assertEqual(b'17 19\n', stdout)

        self.assertEqual(
            self._owner_projection('unix:///scope.sock', host_uid=1007, host_gid=2009) +
            self._owner_projection('unix:///standalone-b.sock', host_uid=1007, host_gid=2009),
            (root / 'identity-arguments').read_text().splitlines(),
        )

    def test_missing_active_endpoint_never_falls_back_to_standalone_selection(self):
        for mutation in ('_acq_endpoint=', 'unset _acq_endpoint'):
            with self.subTest(mutation=mutation):
                (status, stdout, stderr, root) = self.run_mapping(
                    r'''
NMR_SELECTED_DOCKER_ENDPOINT=unix:///standalone.sock
mapped() { '''
                    + mutation
                    + r'''; acquisition_map_owner uid gid fixture:identity 1007 2009; }
acquisition_scope --endpoint unix:///scope.sock --bootstrap-image fixture:bootstrap -- mapped
'''
                )

                self.assertEqual(2, status, msg=stderr)
                self.assertEqual(b'', stdout)
                self.assertFalse((root / 'identity-arguments').exists())

    def test_missing_standalone_selection_does_not_reuse_stale_scope_endpoint(self):
        for selection in ('unset NMR_SELECTED_DOCKER_ENDPOINT', 'NMR_SELECTED_DOCKER_ENDPOINT='):
            with self.subTest(selection=selection):
                (status, stdout, stderr, root) = self.run_mapping(
                    r'''
_acq_endpoint=unix:///stale.sock
'''
                    + selection
                    + r'''
acquisition_map_owner uid gid fixture:identity 1007 2009
'''
                )

                self.assertEqual(2, status, msg=stderr)
                self.assertEqual(b'', stdout)
                self.assertFalse((root / 'identity-arguments').exists())

    def test_inactive_scope_operations_and_invalid_state_cannot_dispatch(self):
        for state in ('unset _acq_active', '_acq_active=false', '_acq_active=invalid'):
            with self.subTest(state=state):
                (status, stdout, stderr, root) = self.run_mapping(
                    state
                    + r'''
grants=(--read-only) application=(-c ignored)
route_status=0 worker_status=0
acquisition_set_route system || route_status=$?
acquisition_worker offline result fixture:image grants application || worker_status=$?
printf '%s %s\n' "$route_status" "$worker_status"
'''
                )

                self.assertEqual(0, status, msg=stderr)
                self.assertEqual(b'2 2\n', stdout)
                self.assertFalse((root / 'identity-arguments').exists())

    def test_invalid_scope_state_is_never_treated_as_inactive(self):
        (status, stdout, stderr, root) = self.run_mapping(
            r'''
_acq_active=invalid
_acq_endpoint=unix:///unchanged.sock
NMR_SELECTED_DOCKER_ENDPOINT=unix:///selected.sock
uid=unchanged gid=unchanged
map_status=0 scope_status=0
acquisition_map_owner uid gid fixture:identity 1007 2009 || map_status=$?
acquisition_scope --endpoint unix:///new.sock --bootstrap-image fixture:bootstrap -- : || scope_status=$?
printf '%s %s %s %s\n' "$map_status" "$scope_status" "$uid" "$gid"
[[ $_acq_active == invalid && $_acq_endpoint == unix:///unchanged.sock ]]
'''
        )

        self.assertEqual(0, status, msg=stderr)
        self.assertEqual(b'2 2 unchanged unchanged\n', stdout)
        self.assertFalse((root / 'identity-arguments').exists())

    def test_missing_worker_arguments_fail_before_mapping(self):
        for arguments in ('', '--timeout', '--timeout 30'):
            with self.subTest(arguments=arguments):
                (status, stdout, stderr, root) = self.run_mapping(
                    r'''
worker() { acquisition_worker '''
                    + arguments
                    + r'''; }
acquisition_scope --endpoint unix:///scope.sock --bootstrap-image fixture:bootstrap -- worker
'''
                )

                self.assertEqual(2, status, msg=stderr)
                self.assertEqual(b'', stdout)
                self.assertNotIn(b'unbound variable', stderr)
                self.assertFalse((root / 'identity-arguments').exists())

    def test_nested_scope_refusal_preserves_the_outer_cleanup_owner(self):
        (status, stdout, stderr, root) = self.run_mapping(
            r'''
outer() {
    local endpoint=$_acq_endpoint scratch=$operation_directory owner=$operation_owner_pid
    local saved_traps status=0
    saved_traps=$(trap -p EXIT HUP INT TERM)
    acquisition_scope --endpoint unix:///nested.sock --bootstrap-image fixture:nested -- : || status=$?
    [[ $status == 2 && $_acq_endpoint == "$endpoint" && $operation_directory == "$scratch" ]] || return 97
    [[ $operation_owner_pid == "$owner" && $_acq_active == true ]] || return 97
    [[ $(trap -p EXIT HUP INT TERM) == "$saved_traps" ]] || return 97
}
acquisition_scope --endpoint unix:///outer.sock --bootstrap-image fixture:bootstrap -- outer
'''
        )

        self.assertEqual(0, status, msg=stderr)
        self.assertEqual(b'', stdout)
        self.assertFalse((root / 'identity-arguments').exists())

    def launch(self, callback, *, env=None):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        binary = root / 'bin'

        binary.mkdir()
        docker = binary / 'docker'

        # Execute checked-in source through a symlink; scratch remains noexec.
        docker.symlink_to(pathlib.Path(__file__).resolve().parent / "fixtures/acquisition_engine.sh")

        script = r'''
set -uo pipefail
if [[ ${OWNER_ERREXIT:-0} == 1 ]]; then set -e; fi
source "$ACQUISITION_SOURCE_ROOT/acquisition_tool/owner.sh"
# Replace only the public mapping port: the scope, workers, native client
# supervisor, signal handlers and engine retirement remain real.
acquisition_map_owner() { printf -v "$1" '%s' 0; printf -v "$2" '%s' 0; printf '%s\n' "$3" >> "$STATE/map-images"; }
receipt="$STATE/retired"
trap 'code=$?; if [[ -f "$receipt" ]] && cmp -s "$receipt" <(printf "retired\n"); then ready=yes; else ready=no; fi; printf "%s %s\n" "$code" "$ready" >> "$STATE/caller-exit"; printf "%s" "$operation_diagnostic" > "$STATE/owner-diagnostic"; if [[ ${CALLER_EXITS:-0} == 1 ]]; then exit "$code"; fi' EXIT
grants=(--read-only --entrypoint python)
application=(-c ignored)
callback() {
    printf '%s\n' "$operation_directory" > "$STATE/scratch"
    CALLBACK_BODY
}
if [[ -v CALLER_TERM_TRAP ]]; then trap "$CALLER_TERM_TRAP" TERM; fi
acquisition_scope --endpoint unix:///var/run/docker.sock --bootstrap-image fixture:bootstrap --retired-receipt "$receipt" -- callback
'''.replace('CALLBACK_BODY', callback)

        injected = {}

        if env is not None:
            injected.update(env)

        if 'ACQUISITION_STDOUT_STAT_FAULT' in injected:
            (binary / 'stat').symlink_to(pathlib.Path(__file__).resolve().parent / 'fixtures/acquisition_engine.sh')

        if 'CLIENT_CLEANUP_FAILURE' in injected:
            (binary / 'rm').symlink_to(pathlib.Path(__file__).resolve().parent / 'fixtures/acquisition_engine.sh')

        if 'NATIVE_CORRUPT_REMOVAL_ROLE' in injected:
            (binary / 'mv').symlink_to(pathlib.Path(__file__).resolve().parent / 'fixtures/native_command.py')

            injected.update(
                NATIVE_CONTROL=str(root / 'native-control'),
                NATIVE_PUBLICATION_FAILURE='none',
                NATIVE_STATUS_MUTATION='none',
                NATIVE_CORRUPT_READY='1',
            )

        environment = {
            **os.environ,
            'PATH': f'{binary}:{os.environ["PATH"]}',
            'ACQUISITION_COMPOSE_EXIT': '0',
            'FAIL_COMPOSE_DOWN': '0',
            'HOLD_COMPOSE_WORKER': '0',
            'STATE': str(root),
            'ENGINE_STATE': str(root),
            'ACQUISITION_SOURCE_ROOT': str(self.stage_acquisition_source(directory=root)),
            **injected,
        }

        owner_process = subprocess.Popen(
            ['bash', '-c', script],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        def stop():
            if owner_process.poll() is None:
                os.killpg(owner_process.pid, signal.SIGKILL)
                owner_process.communicate()

        self.addCleanup(stop)

        return (owner_process, root)

    def test_compose_workers_preserve_stdout_status_and_repeated_scope_calls(self):
        (caller_process, root) = self.launch(
            r'''
printf 'services: {}\n' > "$STATE/caller.yml"
for attempt in 1 2; do
    result=unchanged
    acquisition_compose_worker offline result "$STATE/caller.yml" worker-offline || return "$?"
    printf 'result=%s\n' "$result"
done
''',
            env={'ACQUISITION_COMPOSE_EXIT': '7'},
        )

        self.assertEqual(
            b'package-output\n'
            b'result=7\n'
            b'package-output\n'
            b'result=7\n',
            self.assert_exit(caller_process, root, 0)
        )

        calls = (root / 'compose-calls').read_text().splitlines()

        self.assertEqual(['run', 'down', 'run', 'down'], [line.split()[1] for line in calls])
        self.assertNotEqual(calls[0].split()[0], calls[2].split()[0])
        self.assertEqual([], list(root.glob('*.volume')))

    def test_compose_cleanup_failure_blocks_result_and_retirement(self):
        (caller_process, root) = self.launch(
            r'''
printf 'services: {}\n' > "$STATE/caller.yml"
result=unchanged
acquisition_compose_worker offline result "$STATE/caller.yml" worker-offline
status=$?
printf 'result=%s\n' "$result"
return "$status"
''',
            env={'FAIL_COMPOSE_DOWN': '1'},
        )

        (stdout, stderr) = caller_process.communicate(timeout=15)

        self.assertEqual(2, caller_process.returncode, msg=stderr)

        self.assertEqual(
            (b'package-output\n'
                b'result=unchanged\n'),
            stdout,
        )

        self.assertEqual(['2 no'], (root / 'caller-exit').read_text().splitlines())
        self.assertEqual(1, sum(line.endswith(' down') for line in (root / 'compose-calls').read_text().splitlines()))
        self.assertEqual(1, len(list(root.glob('*.volume'))))

    def test_compose_cancellation_runs_scope_teardown(self):
        (caller_process, root) = self.launch(
            r'''
printf 'services: {}\n' > "$STATE/caller.yml"
acquisition_compose_worker offline result "$STATE/caller.yml" worker-offline
''',
            env={'HOLD_COMPOSE_WORKER': '1'},
        )

        self.wait_marker(caller_process, root / 'compose-held')
        caller_process.send_signal(signal.SIGTERM)
        (stdout, stderr) = caller_process.communicate(timeout=15)

        self.assertEqual(143, caller_process.returncode, msg=(stdout, stderr))
        self.assertEqual(['143 no'], (root / 'caller-exit').read_text().splitlines())
        self.assertFalse((root / 'retired').exists())
        operation = pathlib.Path((root / 'scratch').read_text().strip())

        self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
        client = pathlib.Path((root / 'engine-client').read_text().split()[1]).parent

        self.addCleanup(shutil.rmtree, client, ignore_errors=True)
        self.assertTrue(operation.is_dir())
        self.assertTrue(client.is_dir())

    def test_repeated_cancellation_does_not_interrupt_engine_removal(self):
        (caller_process, root) = self.launch(
            'acquisition_worker --container-user 0:0 offline result fixture:worker grants application',
            env={'HOLD_REMOVE': 'worker-1'},
        )

        self.wait_marker(caller_process, root / 'started-worker')
        caller_process.send_signal(signal.SIGTERM)
        self.wait_marker(caller_process, root / 'removal-held')

        try:
            process_status = pathlib.Path('/proc', str(caller_process.pid), 'status').read_text()

            ignored_signals = int(
                next(
                    line.split()[1]
                    for line in process_status.splitlines()
                    if line.startswith('SigIgn:')
                ),
                16
            )

            cleanup_signals = sum((1 << (number - 1)) for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))

            self.assertEqual(cleanup_signals, ignored_signals & cleanup_signals)
            caller_process.send_signal(signal.SIGINT)
            caller_process.send_signal(signal.SIGHUP)
            self.assertIsNone(caller_process.poll(), 'Repeated cancellation interrupted held engine removal')
            self.assertFalse((root / 'retired').exists())
            self.assertTrue(list(root.glob('live-*')))
        finally:
            (root / 'release-removal').touch()

        self.assert_exit(caller_process, root, 143)
        self.assertFalse(list(root.glob('live-*')))

    def wait_marker(self, process, marker):
        deadline = time.monotonic() + 15

        while (not marker.exists()) and (time.monotonic() < deadline):
            if process.poll() is not None:
                self.fail(f'owner exited before {marker.name}: {process.communicate()}')

            time.sleep(0.01)

        self.assertTrue(marker.exists(), msg=f'owner did not create {marker}')

    def rescue_native_removal(self, observed, scope_pid, operation, client):
        # A retained PID alone does not authorize signalling a group.
        anchor = observed['anchor']

        command = pathlib.Path(f'/proc/{anchor}/cmdline').read_bytes().split(b'\0')[:-1]
        start = pathlib.Path(f'/proc/{anchor}/stat').read_text().rsplit(')', 1)[1].split()[19]

        self.assertEqual(observed['command'], [os.fsdecode(part) for part in command])
        self.assertEqual(observed['start'], start)
        self.assertEqual(str(pathlib.Path(observed['directory']) / 'status'), observed['command'][4])
        self.assertEqual(anchor, os.getpgid(anchor))
        self.assertEqual(scope_pid, os.getsid(anchor))
        os.killpg(anchor, signal.SIGKILL)
        deadline = time.monotonic() + 5

        while pathlib.Path(f'/proc/{anchor}').exists() and (time.monotonic() < deadline):
            time.sleep(0.01)

        self.assertFalse(pathlib.Path(f'/proc/{anchor}').exists())

        for directory in (pathlib.Path(observed['directory']), operation, client):
            shutil.rmtree(directory)

    def assert_exit(self, process, root, status):
        (stdout, stderr) = process.communicate(timeout=15)

        self.assertEqual(status, process.returncode, msg=(stdout, stderr))
        self.assertEqual([f'{status} yes'], (root / 'caller-exit').read_text().splitlines(), msg=(stdout, stderr))

        return stdout

    def test_callback_return_and_exit_preserve_status_and_retire_before_caller_exit(self):
        for action in ('return 2', 'exit 2'):
            with self.subTest(action=action):
                (caller_process, root) = self.launch(action)

                self.assert_exit(caller_process, root, 2)

    def test_reporting_cancellation_reaches_restored_caller_disposition(self):
        callback = r'''
python3 -I -S -B - <<'PY'
import os
os.set_blocking(2, False)
try:
    while True:
        os.write(2, b'x' * 4096)
except BlockingIOError:
    pass
finally:
    os.set_blocking(2, True)
PY
_acq_fail 'scope reporter barrier'
return 2
'''

        cases = (
            ('default', {}, -signal.SIGTERM),
            ('custom', {'CALLER_TERM_TRAP': 'printf "handled\\n" > "$STATE/caller-term"; exit 77'}, 77),
            ('ignored', {'CALLER_TERM_TRAP': ''}, 2),
        )

        for (disposition, environment, expected) in cases:
            with self.subTest(disposition=disposition):
                (caller_process, root) = self.launch(callback, env=environment)
                reporter = None
                deadline = time.monotonic() + 15

                while (reporter is None) and (time.monotonic() < deadline):
                    self.assertIsNone(caller_process.poll(), msg='owner exited before blocked reporter')
                    pending = [caller_process.pid]

                    while pending:
                        parent = pending.pop()

                        try:
                            children = pathlib.Path(f'/proc/{parent}/task/{parent}/children').read_text().split()
                        except (FileNotFoundError, ProcessLookupError):
                            # A transient child can exit between listing its PID
                            # and reading its own children. Keep looking for the reporter.
                            continue

                        for child in children:
                            pid = int(child)

                            pending.append(pid)

                            try:
                                argv = pathlib.Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')[:-1]
                                channel = pathlib.Path(f'/proc/{pid}/wchan').read_text().strip()
                                session = os.getsid(pid)
                            except (FileNotFoundError, ProcessLookupError):
                                continue

                            if (
                                (len(argv) == 9) and
                                (argv[:4] == [b'python3', b'-I', b'-S', b'-B']) and
                                (pathlib.Path(os.fsdecode(argv[4])).name == 'operation_report.py') and
                                (argv[-3:] == [b'', b'', b'']) and
                                argv[-4].endswith(b'scope reporter barrier\n') and
                                (str(root / 'retired.logs').encode() in argv[-4]) and
                                (channel in {'pipe_write', 'anon_pipe_write'}) and
                                (session == caller_process.pid)
                            ):
                                reporter = pid

                    if reporter is None:
                        time.sleep(0.005)

                self.assertIsNotNone(reporter, msg='no owned blocked reporter observed')
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                caller_process.send_signal(signal.SIGTERM)
                self.assertEqual(expected, caller_process.wait(timeout=5))
                (stdout, stderr) = caller_process.communicate(timeout=5)

                self.assertEqual(b'', stdout, msg=stderr)
                self.assertFalse(pathlib.Path(f'/proc/{reporter}').exists())
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())

                if disposition == 'custom':
                    self.assertEqual('handled\n', (root / 'caller-term').read_text())
                    self.assertEqual(['77 yes'], (root / 'caller-exit').read_text().splitlines())
                elif disposition == 'ignored':
                    self.assertEqual(['2 yes'], (root / 'caller-exit').read_text().splitlines())

    def test_ordinary_reporter_status143_is_not_cancellation(self):
        (caller_process, root) = self.launch(
            r'''
_acq_fail 'ordinary reporter status'
original_native=$(declare -f inference_native)
eval "${original_native/#inference_native/fixture_native}"
inference_native() {
    if [[ $1 == 'operation reporting' ]]; then
        inference_cancellation_status=0
        inference_retirement_confirmed=true
        return 143
    fi
    fixture_native "$@"
}
return 2
'''
        )

        self.assert_exit(caller_process, root, 2)

        self.assertIn(
            'Operation stderr delivery failed (status 143; reporter retired: true)',
            (root / 'owner-diagnostic').read_text(),
        )

    def _failed_readiness(self):
        outputs = []

        cases = (
            ('stopped', b'stopped\n', b'false\n', b'', 1, '0', b'stopped before becoming ready'),
            (
                'inspect-failed',
                b'inspect-failed 37\n',
                b'',
                b'private inspect cause\n',
                1,
                '23',
                b'running state could not be verified',
            ),
            (
                'malformed',
                b'invalid-state\n',
                b'private malformed state\n',
                b'',
                1,
                '0',
                b'running state could not be verified',
            ),
            ('exhausted', b'checks-exhausted\n', b'true\n', b'', 100, '37', b'did not become ready'),
        )

        for role in ('gateway', 'relay'):
            for (scenario, reason, state, inspect_error, polls, log_status, public_reason) in cases:
                with self.subTest(role=role, scenario=scenario):
                    (caller_process, root) = self.launch(
                        'acquisition_set_route system; '
                        'acquisition_worker online status fixture:local grants application',
                        env={
                            'READINESS_ROLE': role,
                            'READINESS_SCENARIO': scenario,
                            'READINESS_LOG_STATUS': log_status,
                        },
                    )

                    (stdout, stderr) = caller_process.communicate(timeout=20)
                    operation = pathlib.Path((root / 'scratch').read_text().strip())

                    self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                    self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
                    self.assertEqual(b'', stdout)
                    self.assertEqual(['2 yes'], (root / 'caller-exit').read_text().splitlines())
                    self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                    self.assertEqual([], list(root.glob('live-*')))
                    expected_roles = ['gateway']

                    if role == 'relay':
                        expected_roles.insert(0, 'relay')

                    self.assertEqual(expected_roles, (root / 'removal-attempts').read_text().splitlines())
                    self.assertEqual([role] * polls, (root / 'readiness-inspections').read_text().splitlines())
                    self.assertEqual([role], (root / 'readiness-logs').read_text().splitlines())
                    self.assertIn(str(operation).encode(), stderr)
                    self.assertIn(f'{role} readiness failed'.encode(), stderr)
                    self.assertIn(public_reason, stderr)

                    if scenario == 'inspect-failed':
                        self.assertIn(b'inspect status 37', stderr)

                    if log_status != '0':
                        self.assertIn(f'logs (status {log_status})'.encode(), stderr)

                    outputs.append(stdout + stderr)

                    self.assertEqual(0o700, operation.stat().st_mode & 0o777)
                    evidence = operation / role

                    expected = {
                        'readiness-reason': reason,
                        'state': state,
                        'state.stderr': inspect_error,
                        'logs': b'private container stdout\n',
                        'logs.stderr': b'private container stderr\n',
                        'log-status': (log_status + '\n').encode(),
                    }

                    for (name, contents) in expected.items():
                        evidence_file_path = evidence / name

                        self.assertEqual(contents, evidence_file_path.read_bytes(), msg=str(evidence_file_path))
                        self.assertEqual(0o600, evidence_file_path.stat().st_mode & 0o777)
                        self.assertLess(evidence_file_path.stat().st_size, 4096)

                    match = re.search(
                        r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                        (root / 'engine-client').read_text()
                    )

                    self.assertIsNotNone(match)
                    self.assertFalse(pathlib.Path(match.group(1)).exists())

        return outputs

    def test_failed_readiness_retains_causes_after_container_retirement(self):
        self._failed_readiness()

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_failed_readiness_diagnostics_omit_cause_text(self):
        for output in self._failed_readiness():
            for private in (
                b'private inspect cause',
                b'private malformed state',
                b'private container stdout',
                b'private container stderr',
            ):
                self.assertNotIn(private, output)

    def test_private_metadata_receipts_must_remain_below_the_native_file_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = pathlib.Path(directory) / 'receipt'

            for (size, expected_status) in ((0, 0), (4095, 0), (4096, 1)):
                with self.subTest(size=size):
                    receipt.write_bytes(b'x' * size)

                    completed_process = subprocess.run(
                        [
                            'bash',
                            '-c',
                            'source host/tools/container_operation.sh; operation_private_receipt "$1"',
                            'bash',
                            str(receipt),
                        ],
                        capture_output=True,
                        timeout=5,
                        check=False,
                    )

                    self.assertEqual(expected_status, completed_process.returncode, msg=completed_process.stderr)
                    self.assertEqual(b'', completed_process.stdout)
                    self.assertEqual(b'', completed_process.stderr)

    def test_pending_container_receipts_are_admitted_before_opening(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            identifier = 'a' * 64
            stdout_receipt = root / 'stdout'

            stdout_receipt.write_text(identifier + '\n')

            for receipt_shape in (
                'fifo',
                'missing',
                'directory',
                'symlink',
                'empty',
                'oversized',
                'mismatch',
                'canonical',
            ):
                receipt = root / receipt_shape

                match receipt_shape:
                    case 'fifo':
                        os.mkfifo(receipt)
                    case 'directory':
                        receipt.mkdir()
                    case 'symlink':
                        receipt.symlink_to(root / 'fifo')
                    case 'empty':
                        receipt.touch()
                    case 'oversized':
                        receipt.write_text(identifier + 'x' * 4096)
                    case 'mismatch':
                        receipt.write_text('b' * 64 + '\n')
                    case 'canonical':
                        receipt.write_text(identifier + '\n')

                for cancelled in (False, True):
                    with self.subTest(receipt_shape=receipt_shape, cancelled=cancelled):
                        admission = subprocess.run(
                            [
                                'bash',
                                '-eu',
                                '-o',
                                'pipefail',
                                '-c',
                                '''source host/tools/container_operation.sh
operation_pending_cid=$1
operation_pending_receipt=$2
operation_created_containers=()
declare -A operation_removal_state=()
create_pending=true
status=0
operation_admit_pending_container "$3" || status=$?
printf '%s %s %s\\n' "$status" "$create_pending" "${#operation_created_containers[@]}"
''',
                                'receipt-admission',
                                str(receipt),
                                str(stdout_receipt),
                                str(cancelled).lower(),
                            ],
                            capture_output=True,
                            timeout=2,
                            check=False,
                        )

                        self.assertEqual(0, admission.returncode, admission.stderr)

                        self.assertEqual(
                            b'0 false 1\n' if receipt_shape == 'canonical' else b'2 true 0\n',
                            admission.stdout
                        )

                        self.assertEqual(b'', admission.stderr)

    def test_unknown_or_capped_create_output_size_retains_unadmitted_gateway(self):
        cases = (
            ('failure', {'ACQUISITION_STDOUT_STAT_FAULT': 'failure'}),
            ('nonnumeric', {'ACQUISITION_STDOUT_STAT_FAULT': 'nonnumeric'}),
            ('cap', {'CAP_CREATE_STDOUT_ROLE': 'gateway'}),
        )

        for (fault, environment) in cases:
            with self.subTest(fault=fault):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online status fixture:local grants application',
                    env=environment,
                )

                (stdout, stderr) = caller_process.communicate(timeout=20)
                operation = pathlib.Path((root / 'scratch').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)

                match = re.search(
                    r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                    (root / 'engine-client').read_text()
                )

                self.assertIsNotNone(match)
                private_client = pathlib.Path(match.group(1))

                self.addCleanup(shutil.rmtree, private_client, ignore_errors=True)
                self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
                self.assertEqual(b'', stdout)
                self.assertIn(b'Cannot confirm container creation', stderr)
                self.assertIn(b'Operation effects or resource retirement could not be confirmed.', stderr)
                self.assertEqual(['2 no'], (root / 'caller-exit').read_text().splitlines())
                self.assertFalse((root / 'retired').exists())
                self.assertEqual([], list(root.glob('start-*')))
                self.assertEqual([], list(root.glob('rm-*')))
                self.assertFalse((root / 'removal-attempts').exists())
                self.assertEqual('1', (root / 'counter').read_text())
                identifier = f'{1:064x}'

                self.assertEqual(
                    {f'live-{identifier}'},
                    {
                        live_marker_path.name
                        for live_marker_path in root.glob('live-*')
                    }
                )

                self.assertTrue(operation.is_dir())
                self.assertTrue(private_client.is_dir())
                self.assertEqual(identifier.encode() + b'\n', (operation / 'container-1.cid').read_bytes())
                receipt = operation / 'create-1'

                if fault == 'cap':
                    self.assertEqual(4096, receipt.stat().st_size)
                    self.assertEqual(b' ' * 4096, receipt.read_bytes())
                    self.assertFalse((root / 'stat-fault-reached').exists())
                else:
                    self.assertEqual(fault + '\n', (root / 'stat-fault-reached').read_text())
                    self.assertEqual(identifier.encode() + b'\n', receipt.read_bytes())

    def test_failed_create_exact_pair_owns_cleanup_without_start(self):
        roles = ('gateway', 'relay', 'worker-1')

        for (index, role) in enumerate(roles, 1):
            with self.subTest(role=role):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online status fixture:local grants application',
                    env={'FAIL_CREATE_ROLE': role, 'FAILED_CREATE_OUTPUT': 'exact'},
                )

                (stdout, stderr) = caller_process.communicate(timeout=15)

                self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
                self.assertEqual(['2 yes'], (root / 'caller-exit').read_text().splitlines())
                self.assertIn(b'status 23', stderr)
                self.assertNotIn(b'Private engine stderr path:', stderr)
                self.assertNotIn(b'private create failure canary', stdout + stderr)
                identifiers = [f'{container_number:064x}' for container_number in range(1, index + 1)]

                self.assertEqual(
                    {
                        f'start-{identifier}'
                        for identifier in identifiers[:-1]
                    },
                    {
                        start_marker_path.name
                        for start_marker_path in root.glob('start-*')
                    },
                )

                self.assertEqual(
                    {
                        f'rm-{identifier}'
                        for identifier in identifiers
                    },
                    {
                        removal_marker_path.name
                        for removal_marker_path in root.glob('rm-*')
                    },
                )

                self.assertEqual(list(reversed(roles[:index])), (root / 'removal-attempts').read_text().splitlines())

                self.assertEqual([], list(root.glob('live-*')))
                self.assertFalse(pathlib.Path((root / 'scratch').read_text().strip()).exists())

                match = re.search(
                    r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                    (root / 'engine-client').read_text()
                )

                self.assertIsNotNone(match)
                self.assertFalse(pathlib.Path(match.group(1)).exists())

    def test_failed_create_disagreeing_or_nul_stdout_retains_ownership(self):
        roles = ('gateway', 'relay', 'worker-1')

        for (index, role) in enumerate(roles, 1):
            for output in ('disagree', 'nul'):
                with self.subTest(role=role, output=output):
                    (caller_process, root) = self.launch(
                        'acquisition_set_route system; '
                        'acquisition_worker online status fixture:local grants application',
                        env={'FAIL_CREATE_ROLE': role, 'FAILED_CREATE_OUTPUT': output},
                    )

                    (stdout, stderr) = caller_process.communicate(timeout=20)
                    operation = pathlib.Path((root / 'scratch').read_text().strip())

                    self.addCleanup(shutil.rmtree, operation, ignore_errors=True)

                    match = re.search(
                        r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                        (root / 'engine-client').read_text()
                    )

                    self.assertIsNotNone(match)
                    client = pathlib.Path(match.group(1))

                    self.addCleanup(shutil.rmtree, client, ignore_errors=True)
                    self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
                    self.assertEqual(['2 no'], (root / 'caller-exit').read_text().splitlines())
                    self.assertFalse((root / 'retired').exists())
                    self.assertTrue(operation.is_dir())
                    self.assertTrue(client.is_dir())
                    self.assertIn(b'status 23', stderr)
                    private_stderr = operation / f'create-{index}.stderr'

                    self.assertIn(str(private_stderr).encode(), stderr)
                    self.assertEqual(b'private create failure canary\n', private_stderr.read_bytes())
                    self.assertNotIn(b'private create failure canary', stdout + stderr)
                    identifiers = [f'{container_number:064x}' for container_number in range(1, index + 1)]

                    self.assertEqual(
                        {
                            f'start-{identifier}'
                            for identifier in identifiers[:-1]
                        },
                        {
                            start_marker_path.name
                            for start_marker_path in root.glob('start-*')
                        },
                    )

                    self.assertEqual([], list(root.glob('rm-*')))
                    self.assertFalse((root / 'removal-attempts').exists())

                    self.assertEqual(
                        {
                            f'live-{identifier}'
                            for identifier in identifiers
                        },
                        {
                            live_marker_path.name
                            for live_marker_path in root.glob('live-*')
                        },
                    )

                    identifier = identifiers[-1].encode()

                    self.assertEqual(identifier + b'\n', (operation / f'container-{index}.cid').read_bytes())
                    expected = f'{9:064d}\n'.encode() if output == 'disagree' else identifier + b'\0'

                    self.assertEqual(expected, (operation / f'create-{index}').read_bytes())

    def test_term_to_parent_during_worker_retires_then_chains_caller_exit(self):
        (caller_process, root) = self.launch('acquisition_worker offline status fixture:local grants application')

        self.wait_marker(caller_process, root / 'started-worker')
        caller_process.send_signal(signal.SIGTERM)
        self.assert_exit(caller_process, root, 143)
        self.assertTrue((root / 'removed-worker').exists())
        self.assertEqual(b'private worker-1 stderr\n', (root / 'retired.logs/worker-1/stderr.log').read_bytes())

    def test_cancelled_create_uses_only_admissible_identity_for_cleanup(self):
        roles = ('gateway', 'relay', 'worker-1')

        for (index, role) in enumerate(roles, 1):
            for output in ('empty', 'exact', 'disagree', 'nul'):
                with self.subTest(role=role, output=output):
                    (caller_process, root) = self.launch(
                        'acquisition_set_route system; '
                        'acquisition_worker online status fixture:local grants application',
                        env={'FAIL_CREATE_ROLE': role, 'FAILED_CREATE_OUTPUT': output, 'HOLD_FAILED_CREATE': '1'},
                    )

                    try:
                        self.wait_marker(caller_process, root / 'create-held')
                        client_pid = int((root / 'create-held').read_text())
                        anchor_pid = os.getpgid(client_pid)

                        self.assertEqual(caller_process.pid, os.getsid(anchor_pid))
                        self.assertTrue(pathlib.Path('/proc', str(client_pid)).exists())
                        self.assertIsNone(caller_process.poll())
                        operation = pathlib.Path((root / 'scratch').read_text().strip())

                        self.addCleanup(shutil.rmtree, operation, ignore_errors=True)

                        match = re.search(
                            r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                            (root / 'engine-client').read_text()
                        )

                        self.assertIsNotNone(match)
                        private_client = pathlib.Path(match.group(1))

                        self.addCleanup(shutil.rmtree, private_client, ignore_errors=True)
                        identifiers = [f'{container_number:064x}' for container_number in range(1, index + 1)]
                        identifier = identifiers[-1].encode()
                        cid = operation / f'container-{index}.cid'
                        create_stdout = operation / f'create-{index}'

                        self.assertEqual(identifier + b'\n', cid.read_bytes())

                        if output == 'empty':
                            # A complete EOF receipt permits recovery before stdout publication.
                            cid.write_bytes(identifier)

                            (expected_cid, expected_stdout) = (identifier, b'')

                            self.assertEqual(64, cid.stat().st_size)
                        elif output == 'exact':
                            expected_cid = expected_stdout = identifier + b'\n'
                        elif output == 'disagree':
                            (expected_cid, expected_stdout) = (identifier + b'\n', f'{9:064d}\n'.encode())
                        else:
                            (expected_cid, expected_stdout) = (identifier + b'\n', identifier + b'\0')

                        self.assertEqual(expected_cid, cid.read_bytes())
                        self.assertEqual(expected_stdout, create_stdout.read_bytes())
                        self.assertEqual(str(index), (root / 'counter').read_text())
                        caller_process.send_signal(signal.SIGTERM)
                        (stdout, stderr) = caller_process.communicate(timeout=15)

                        self.assertEqual(143, caller_process.returncode, msg=(stdout, stderr))
                        self.assertEqual(b'', stdout)
                        self.assertFalse(pathlib.Path('/proc', str(client_pid)).exists())
                        self.assertFalse(pathlib.Path('/proc', str(anchor_pid)).exists())

                        self.assertEqual(
                            {
                                f'start-{container_id}'
                                for container_id in identifiers[:-1]
                            },
                            {
                                start_marker_path.name
                                for start_marker_path in root.glob('start-*')
                            },
                        )

                        self.assertEqual(str(index), (root / 'counter').read_text())

                        if output in ('empty', 'exact'):
                            self.assertEqual(
                                {
                                    f'rm-{container_id}'
                                    for container_id in identifiers
                                },
                                {
                                    removal_marker_path.name
                                    for removal_marker_path in root.glob('rm-*')
                                },
                            )

                            self.assertEqual(
                                list(reversed(roles[:index])),
                                (root / 'removal-attempts').read_text().splitlines()
                            )

                            self.assertEqual([], list(root.glob('live-*')))
                            self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                            self.assertEqual(['143 yes'], (root / 'caller-exit').read_text().splitlines())
                            self.assertFalse(operation.exists())
                            self.assertFalse(private_client.exists())
                        else:
                            self.assertEqual([], list(root.glob('rm-*')))
                            self.assertFalse((root / 'removal-attempts').exists())

                            self.assertEqual(
                                {
                                    f'live-{container_id}'
                                    for container_id in identifiers
                                },
                                {
                                    live_marker_path.name
                                    for live_marker_path in root.glob('live-*')
                                },
                            )

                            self.assertFalse((root / 'retired').exists())
                            self.assertEqual(['143 no'], (root / 'caller-exit').read_text().splitlines())
                            self.assertTrue(operation.is_dir())
                            self.assertTrue(private_client.is_dir())
                            self.assertEqual(expected_cid, cid.read_bytes())
                            self.assertEqual(expected_stdout, create_stdout.read_bytes())
                    finally:
                        if caller_process.poll() is None:
                            caller_process.send_signal(signal.SIGTERM)
                            caller_process.communicate(timeout=35)

    def test_errexit_unwind_retires_the_session_before_caller_exit(self):
        (caller_process, root) = self.launch(
            'acquisition_set_route system; acquisition_worker online status fixture:local grants application; false',
            env={'OWNER_ERREXIT': '1', 'WORKER_STATUS': '0'},
        )

        try:
            self.assert_exit(caller_process, root, 1)

            self.assertEqual(['worker-1', 'relay', 'gateway'], (root / 'removal-attempts').read_text().splitlines())
        finally:
            # The negative control deliberately loses the old owner's locals;
            # its fake engine has no live resources beyond these exact files.
            if (root / 'scratch').exists():
                shutil.rmtree(pathlib.Path((root / 'scratch').read_text().strip()), ignore_errors=True)

            if (root / 'engine-client').exists():
                match = re.search(
                    r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                    (root / 'engine-client').read_text()
                )

                if match:
                    shutil.rmtree(pathlib.Path(match.group(1)), ignore_errors=True)

    def test_worker_client_uses_private_empty_configuration_and_scrubbed_environment(self):
        with tempfile.TemporaryDirectory() as inherited:
            original = b'{"auths":{"fixture":{"auth":"private-canary"}}}\n'
            configuration = pathlib.Path(inherited) / 'config.json'

            configuration.write_bytes(original)

            poisoned = dict.fromkeys(
                (
                    'DOCKER_HOST',
                    'DOCKER_CONTEXT',
                    'DOCKER_TLS',
                    'DOCKER_TLS_VERIFY',
                    'DOCKER_CERT_PATH',
                    'DOCKER_AUTH_CONFIG',
                    'DOCKER_CUSTOM_HEADERS',
                    'DOCKER_API_VERSION',
                    'DOCKER_DEFAULT_PLATFORM',
                    'DOCKER_BUILDKIT',
                    'BUILDX_BUILDER',
                    'BUILDX_CONFIG',
                    'HTTP_PROXY',
                    'HTTPS_PROXY',
                    'ALL_PROXY',
                    'NO_PROXY',
                    'http_proxy',
                    'https_proxy',
                    'all_proxy',
                    'no_proxy',
                    'COMPOSE_REMOVE_ORPHANS',
                    'COMPOSE_ENV_FILES',
                    'COMPOSE_FUTURE_SETTING',
                ),
                'private-environment-canary',
            )

            (process, root) = self.launch(
                'acquisition_worker offline status fixture:worker grants application; return "$status"',
                env=poisoned | {'DOCKER_CONFIG': inherited, 'WORKER_STATUS': '0', 'ASSERT_PRIVATE_CLIENT': '1'},
            )

            stdout = self.assert_exit(process, root, 0)
            paths = (root / 'private-client-paths').read_text().splitlines()

            self.assertGreater(len(paths), 1)
            self.assertEqual(1, len(set(paths)))
            self.assertNotEqual(inherited, paths[0])
            self.assertFalse(pathlib.Path(paths[0]).parent.exists())
            self.assertEqual(original, configuration.read_bytes())
            self.assertNotIn(b'private-canary', stdout)
            self.assertNotIn(b'private-environment-canary', stdout)
            self.assertEqual('retired\n', (root / 'retired').read_text())

    def test_worker_execution_user_is_explicit_without_changing_scope_mapping(self):
        callback = r"""
acquisition_worker --container-user 1000:1001 --timeout 10 offline status fixture:explicit grants application || return $?
[[ ! -f $STATE/map-images ]] || return 97
acquisition_worker offline status fixture:mapped grants application || return $?
"""

        (process, root) = self.launch(callback, env={'WORKER_STATUS': '0'})

        self.assert_exit(process, root, 0)
        arguments = (root / 'create-arguments').read_text().splitlines()
        users = [arguments[index + 1] for (index, value) in enumerate(arguments) if value == '--user']

        self.assertEqual(['1000:1001', '0:0'], users)
        self.assertEqual(['fixture:bootstrap'], (root / 'map-images').read_text().splitlines())
        self.assertEqual('retired\n', (root / 'retired').read_text())
        self.assertEqual([], list(root.glob('live-*')))

    def test_online_execution_user_does_not_replace_helper_identity(self):
        (process, root) = self.launch(
            'acquisition_set_route lo; acquisition_worker --container-user 1000:1001 online status fixture:worker grants application',
            env={'WORKER_STATUS': '0'},
        )

        self.assert_exit(process, root, 0)
        arguments = (root / 'create-arguments').read_text().splitlines()
        users = [arguments[index + 1] for (index, value) in enumerate(arguments) if value == '--user']

        self.assertEqual(['0:0', '0:0', '1000:1001'], users)
        self.assertEqual(['fixture:bootstrap'], (root / 'map-images').read_text().splitlines())

    def test_invalid_worker_user_is_refused_before_identity_or_engine_effects(self):
        for option in (
            '--container-user',
            '--container-user user:group',
            '--container-user 01:2',
            '--container-user 1:',
            '--container-user 1:2:3',
            '--container-user 4294967295:1',
            '--container-user 1:2 --container-user 3:4',
            '--timeout 10 --timeout 20',
        ):
            with self.subTest(option=option):
                (process, root) = self.launch(
                    f'acquisition_worker {option} offline status fixture:worker grants application'
                )

                (stdout, stderr) = process.communicate(timeout=20)

                self.assertEqual(2, process.returncode, msg=(stdout, stderr))
                self.assertFalse((root / 'map-images').exists())
                self.assertFalse((root / 'create-arguments').exists())

    def test_worker_result_names_do_not_collide(self) -> None:
        callback = r'''
local status=91 report_status=92
acquisition_worker offline status fixture:first-worker grants application || return $?
acquisition_worker offline report_status fixture:second-worker grants application || return $?
printf '%s %s\n' "$status" "$report_status"
'''

        (caller_process, root) = self.launch(callback, env={'WORKER_STATUS': '7'})

        self.assertIn(b'7 7\n', self.assert_exit(caller_process, root, 0))
        self.assertEqual(['fixture:bootstrap'], (root / 'map-images').read_text().splitlines())

    def test_online_workers_share_one_private_resolver_capture(self):
        (caller_process, root) = self.launch(
            'acquisition_set_route system; acquisition_worker online status fixture:first grants application; '
            'acquisition_worker online status fixture:second grants application',
            env={'WORKER_STATUS': '0'},
        )

        self.assert_exit(caller_process, root, 0)
        arguments = (root / 'create-arguments').read_text().splitlines()

        self.assertEqual(1, arguments.count('--resolver-file'))
        self.assertEqual(1, arguments.count('/gateway-resolv.conf'))
        mounts = [mount_argument for mount_argument in arguments if 'dst=/gateway-resolv.conf' in mount_argument]

        self.assertEqual(1, len(mounts))
        self.assertTrue(mounts[0].endswith('/resolv.conf,dst=/gateway-resolv.conf,readonly'))
        self.assertNotIn('/run/systemd/resolve/resolv.conf', '\n'.join(arguments))

    def test_incomplete_relay_setup_cannot_admit_a_later_worker(self):
        cases = (
            {
                'WORKER_STATUS': '0',
                'READINESS_ROLE': 'relay',
                'READINESS_SCENARIO': 'stopped',
                'READINESS_LOG_STATUS': '0',
            },
            {'WORKER_STATUS': '0', 'INVALID_RELAY_STATE': '1'},
        )

        for environment in cases:
            with self.subTest(environment=environment):
                (caller_process, root) = self.launch(
                    r'''
acquisition_set_route system
first=0 second=0
acquisition_worker online status fixture:first grants application || first=$?
acquisition_worker online status fixture:second grants application || second=$?
printf '%s %s\n' "$first" "$second"
return "$first"
''',
                    env=environment,
                )

                (stdout, stderr) = caller_process.communicate(timeout=20)
                operation = pathlib.Path((root / 'scratch').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
                self.assertEqual(b'2 2\n', stdout, msg=stderr)
                self.assertIn(b'Cannot reuse acquisition route', stderr)
                self.assertIn(b'relay setup did not complete', stderr)
                self.assertEqual('2', (root / 'counter').read_text())
                self.assertFalse((root / 'started-worker').exists())
                self.assertEqual(['relay', 'gateway'], (root / 'removal-attempts').read_text().splitlines())
                self.assertEqual([], list(root.glob('live-*')))
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())

                if 'READINESS_ROLE' in environment:
                    self.assertIn(b'stopped before becoming ready', stderr)

                if 'INVALID_RELAY_STATE' in environment:
                    self.assertIn(b'relay network and running state could not be verified', stderr)
                    self.assertEqual(b'none false\n', (operation / 'relay/mode').read_bytes())

    def test_ordinary_worker_exit_does_not_invalidate_the_shared_route(self):
        (caller_process, root) = self.launch(
            r'''
acquisition_set_route system
acquisition_worker online first fixture:first grants application || return $?
acquisition_worker online second fixture:second grants application || return $?
printf '%s %s\n' "$first" "$second"
''',
            env={'WORKER_STATUS': '7'},
        )

        self.assertEqual(b'7 7\n', self.assert_exit(caller_process, root, 0))
        self.assertEqual('4', (root / 'counter').read_text())

        self.assertEqual(
            ['worker-1', 'worker-2', 'relay', 'gateway'],
            (root / 'removal-attempts').read_text().splitlines()
        )

    def test_scope_retains_private_worker_and_route_logs_after_retirement(self) -> None:
        for (worker_status, capture_status, expected_status) in (('0', '0', 0), ('7', '0', 7), ('0', '37', 2)):
            with self.subTest(worker_status=worker_status, capture_status=capture_status):
                (caller, root) = self.launch(
                    'acquisition_set_route system; '
                    'acquisition_worker online status fixture:local grants application || return $?; return "$status"',
                    env={'WORKER_STATUS': worker_status, 'CAPTURE_LOG_STATUS': capture_status},
                )

                (stdout, stderr) = caller.communicate(timeout=20)

                self.assertEqual(expected_status, caller.returncode, msg=(stdout, stderr))
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                self.assertEqual([], list(root.glob('live-*')))
                self.assertFalse(pathlib.Path((root / 'scratch').read_text().strip()).exists())
                log_root = root / 'retired.logs'

                self.assertIn(str(log_root).encode(), stderr)
                self.assertNotIn(b'private gateway stderr', stderr)
                self.assertEqual(0o700, log_root.stat().st_mode & 0o777)
                roles = (root / 'captured-logs').read_text().splitlines()

                self.assertEqual(['worker-1', 'relay', 'gateway'], roles)

                for (index, role) in enumerate(roles, 1):
                    worker_logs = log_root / f'worker-{index}'

                    self.assertEqual(0o700, worker_logs.stat().st_mode & 0o777)

                    for channel in ('stdout', 'stderr'):
                        log = worker_logs / f'{channel}.log'

                        self.assertEqual(f'private {role} {channel}\n'.encode(), log.read_bytes())
                        self.assertEqual(0o600, log.stat().st_mode & 0o777)

    def test_scope_log_directory_failure_does_not_prevent_retirement(self) -> None:
        (caller, root) = self.launch(
            'printf "block capture" > "$receipt.logs/worker-1"; '
            'acquisition_worker offline status fixture:local grants application',
            env={'WORKER_STATUS': '0'},
        )

        (stdout, stderr) = caller.communicate(timeout=20)

        self.assertEqual(2, caller.returncode, msg=(stdout, stderr))
        self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
        self.assertEqual([], list(root.glob('live-*')))
        self.assertEqual('block capture', (root / 'retired.logs/worker-1').read_text())
        self.assertIn(b'log collection did not complete', stderr)
        self.assertFalse(pathlib.Path((root / 'scratch').read_text().strip()).exists())

    def test_worker_stdout_is_streamed_before_worker_finishes(self):
        (caller_process, root) = self.launch(
            'acquisition_worker offline status fixture:local grants application',
            env={'STREAM_WITNESS': '1', 'WORKER_STATUS': '0'},
        )

        self.wait_marker(caller_process, root / 'started-worker')
        (ready, _, _) = select.select([caller_process.stdout], [], [], 5)

        self.assertTrue(ready, msg='worker output was buffered until completion')
        self.assertEqual(b'streamed\n', caller_process.stdout.readline())
        self.assertIsNone(caller_process.poll())
        (root / 'release-worker').touch()
        self.assert_exit(caller_process, root, 0)

    def test_full_diagnostic_pipe_does_not_prevent_caller_input_cleanup(self):
        for action in ("return 2", "exit 2"):
            with self.subTest(action=action):
                callback = (
                    """
python3 - <<'PY'
import os
os.set_blocking(2, False)
try:
    while True:
        os.write(2, b'x' * 4096)
except BlockingIOError:
    pass
finally:
    os.set_blocking(2, True)
PY
_acq_fail 'fixture diagnostic'
"""
                    + action
                )

                (caller_process, root) = self.launch(callback, env={'CALLER_EXITS': '1'})

                # Do not drain stderr until the caller has observed retirement.
                self.wait_marker(caller_process, root / 'caller-exit')

                self.assert_exit(caller_process, root, 2)

    def test_exiting_caller_trap_preserves_the_framework_diagnostic(self):
        (caller_process, root) = self.launch(
            "_acq_fail 'known framework diagnostic'; exit 2",
            env={'CALLER_EXITS': '1'}
        )

        (stdout, stderr) = caller_process.communicate(timeout=15)

        self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
        self.assertIn(b'known framework diagnostic', stderr)
        self.assertEqual(['2 yes'], (root / 'caller-exit').read_text().splitlines())

    def test_completed_worker_failure_survives_unadmitted_removal_identity(self):
        for status in (37, 143):
            with self.subTest(status=status):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online status fixture:local grants application '
                    '|| return $?; return "$status"',
                    env={'WORKER_STATUS': str(status), 'CORRUPT_COMPLETED_WORKER_CID': 'damaged-worker'},
                )

                (stdout, stderr) = caller_process.communicate(timeout=20)
                operation = pathlib.Path((root / 'scratch').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                client = pathlib.Path((root / 'engine-client').read_text().split()[1]).parent

                self.addCleanup(shutil.rmtree, client, ignore_errors=True)
                self.assertEqual(status, caller_process.returncode, msg=(stdout, stderr))
                self.assertTrue(client.is_dir())
                self.assertTrue(operation.is_dir())
                self.assertEqual(b'damaged-worker\n', (operation / 'container-3.cid').read_bytes())
                self.assertEqual((f'{3:064x}' + '\n').encode(), (operation / 'create-3').read_bytes())
                self.assertFalse((root / 'retired').exists())
                self.assertFalse((root / 'removal-attempts').exists())
                self.assertIn(f'{3:064x}'.encode(), stderr)
                self.assertIn(b'original private CID receipt', stderr)
                self.assertIn(str(status).encode(), stderr)
                self.assertEqual([f'{status} no'], (root / 'caller-exit').read_text().splitlines())

    def test_client_cleanup_preserves_primary_status_and_actual_removal_effect(self):
        cases = (
            (0, 'retain', 41, b'Permission denied'),
            (37, 'retain', 37, b'Permission denied'),
            (0, 'delete', 41, b'failed after deleting the selected directory'),
            (37, 'delete', 37, b'failed after deleting the selected directory'),
        )

        for (status, effect, expected, cause) in cases:
            with self.subTest(status=status, effect=effect):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online status fixture:local grants application '
                    '|| return $?; return "$status"',
                    env={'WORKER_STATUS': str(status), 'CLIENT_CLEANUP_FAILURE': effect},
                )

                (stdout, stderr) = caller_process.communicate(timeout=20)
                client = pathlib.Path((root / 'client-cleanup-path').read_text().strip())

                self.addCleanup(shutil.rmtree, client, ignore_errors=True)
                self.assertEqual(expected, caller_process.returncode, msg=(stdout, stderr))
                self.assertEqual(effect == 'retain', client.is_dir())
                self.assertIn(str(client).encode(), stderr)
                self.assertIn(b'status 41', stderr)
                self.assertIn(cause, stderr)

                if status:
                    self.assertIn(b'already failed with status 37', stderr)

                operation = pathlib.Path((root / 'scratch').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                private_cause = operation / 'client-cleanup.stderr'

                self.assertEqual(0o600, private_cause.stat().st_mode & 0o777)
                self.assertIn(b'status 41', private_cause.read_bytes())
                report = operation / 'finalization.log'

                self.assertEqual(0o600, report.stat().st_mode & 0o777)
                self.assertEqual(stderr, report.read_bytes())
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                self.assertEqual([], list(root.glob('live-*')))
                self.assertEqual([f'{expected} yes'], (root / 'caller-exit').read_text().splitlines())

    def test_client_cleanup_cause_is_reported_without_interrupting_its_producer(self):
        (caller_process, root) = self.launch(
            'printf "%s\\n" "$operation_directory" > "$STATE/scratch"; return 37',
            env={'CLIENT_CLEANUP_FAILURE': 'oversized-cause'},
        )

        (stdout, stderr) = caller_process.communicate(timeout=15)

        self.assertEqual(37, caller_process.returncode, msg=(stdout, stderr))
        operation = pathlib.Path((root / 'scratch').read_text().strip())
        client = pathlib.Path((root / 'client-cleanup-path').read_text().strip())

        self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
        self.addCleanup(shutil.rmtree, client, ignore_errors=True)
        private_cause = operation / 'client-cleanup.stderr'

        self.assertEqual(0o600, private_cause.stat().st_mode & 0o777)
        self.assertEqual(4097, private_cause.stat().st_size)
        self.assertIn(b'cleanup-cause-canary', private_cause.read_bytes())
        self.assertIn(b'cleanup-cause-canary', stderr)
        self.assertIn(b'status 41', stderr)
        self.assertIn(b'truncated after 4096 bytes', stderr)
        self.assertNotIn(b'cleanup-output-tail', stderr)
        self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
        self.assertTrue(client.is_dir())

    def test_caller_cancellation_does_not_suppress_a_client_cleanup_failure(self):
        for (interrupted, status) in ((signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(interrupted=interrupted):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online result fixture:local grants application',
                    env={'STREAM_WITNESS': '1', 'CLIENT_CLEANUP_FAILURE': 'retain'},
                )

                self.wait_marker(caller_process, root / 'started-worker')
                caller_process.send_signal(interrupted)
                (stdout, stderr) = caller_process.communicate(timeout=20)
                operation = pathlib.Path((root / 'scratch').read_text().strip())
                client = pathlib.Path((root / 'client-cleanup-path').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                self.addCleanup(shutil.rmtree, client, ignore_errors=True)
                self.assertEqual(status, caller_process.returncode, msg=(stdout, stderr))
                self.assertIn(f'already failed with status {status}'.encode(), stderr)
                self.assertIn(b'status 41', stderr)
                self.assertIn(b'Permission denied', stderr)
                self.assertEqual(stderr, (operation / 'finalization.log').read_bytes())
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                self.assertEqual([], list(root.glob('live-*')))

    def test_client_cleanup_control_bytes_are_escaped_without_losing_raw_evidence(self):
        (caller_process, root) = self.launch(
            'printf "%s\\n" "$operation_directory" > "$STATE/scratch"; return 37',
            env={'CLIENT_CLEANUP_FAILURE': 'binary-cause'},
        )

        (stdout, stderr) = caller_process.communicate(timeout=15)

        self.assertEqual(37, caller_process.returncode, msg=(stdout, stderr))
        operation = pathlib.Path((root / 'scratch').read_text().strip())
        client = pathlib.Path((root / 'client-cleanup-path').read_text().strip())

        self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
        self.addCleanup(shutil.rmtree, client, ignore_errors=True)

        self.assertTrue((operation / 'client-cleanup.stderr')
        .read_bytes()
        .startswith(b'cleanup\0cause\r\n'
            b'\n'))

        self.assertIn(
            (b'cleanup\\x00cause\\r\n'
                b'\n'),
            stderr,
        )

        self.assertNotIn(b'ignored null byte', stderr)
        self.assertNotIn(b'\0', stderr)
        self.assertNotIn(b'truncated after', stderr)

    def test_client_cleanup_failure_finishes_before_public_stderr_is_drained(self):
        callback = r'''
printf '%s\n' "$operation_directory" > "$STATE/scratch"
if [[ $CLIENT_CLEANUP_FAILURE == capture-directory ]]; then mkdir -- "$operation_directory/client-cleanup.stderr"; fi
python3 -I -S -B - <<'PY'
import os
os.set_blocking(2, False)
try:
    while True:
        os.write(2, b'x' * 4096)
except BlockingIOError:
    pass
finally:
    os.set_blocking(2, True)
PY
return 37
'''

        for failure in ('retain', 'oversized-cause', 'capture-directory'):
            with self.subTest(failure=failure):
                (caller_process, root) = self.launch(callback, env={'CLIENT_CLEANUP_FAILURE': failure})

                self.wait_marker(caller_process, root / 'client-cleanup-path')
                operation = pathlib.Path((root / 'scratch').read_text().strip())
                client = pathlib.Path((root / 'client-cleanup-path').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)
                self.addCleanup(shutil.rmtree, client, ignore_errors=True)
                self.assertEqual(37, caller_process.wait(timeout=10))
                (stdout, stderr) = caller_process.communicate(timeout=3)

                self.assertEqual(b'', stdout)
                self.assertEqual({ord('x')}, set(stderr))
                self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
                self.assertTrue(client.is_dir())

                self.assertIn(
                    'Operation stderr delivery failed (status 124; reporter retired: true)',
                    (root / 'owner-diagnostic').read_text(),
                )

                report = operation / 'finalization.log'

                self.assertEqual(0o600, report.stat().st_mode & 0o777)
                detail = report.read_bytes()

                self.assertIn(b'already failed with status 37', detail)
                self.assertIn(b'status 41', detail)

                if failure == 'capture-directory':
                    self.assertIn(b'destination is a directory', detail)
                elif failure == 'oversized-cause':
                    self.assertIn(b'truncated after 4096 bytes', detail)
                else:
                    self.assertIn(b'Permission denied', detail)

    def test_failed_removal_can_settle_absence_without_repeating_the_mutation(self):
        (caller_process, root) = self.launch(
            'acquisition_set_route system; acquisition_worker online status fixture:local grants application',
            env={'WORKER_STATUS': '0', 'FAIL_REMOVE_AFTER_EFFECT': 'worker-1'},
        )

        (stdout, stderr) = caller_process.communicate(timeout=20)

        self.assertEqual(2, caller_process.returncode, msg=(stdout, stderr))
        self.assertIn(f'Removal of container {3:064x} returned status 23; absence confirmed.'.encode(), stderr)

        self.assertEqual(['worker-1', 'relay', 'gateway'], (root / 'removal-attempts').read_text().splitlines())

        self.assertEqual([], list(root.glob('live-*')))
        self.assertEqual(b'retired\n', (root / 'retired').read_bytes())
        self.assertEqual(['2 yes'], (root / 'caller-exit').read_text().splitlines())
        self.assertFalse(pathlib.Path((root / 'scratch').read_text().strip()).exists())

    def test_unknown_native_removal_retains_scope_and_blocks_later_workers(self) -> None:
        # Route removal happens after the callback returns. Worker removal
        # happens inside it, allowing a later admission attempt after the fault.
        for (selected, roles, expected) in (
            ('gateway', ('gateway',), '2 0\n'),
            ('relay', ('gateway', 'relay'), '2 0\n'),
            ('worker-1', ('gateway', 'relay', 'worker-1'), '2 2\n'),
        ):
            with self.subTest(selected=selected):
                environment = {'NATIVE_CORRUPT_REMOVAL_ROLE': selected, 'WORKER_STATUS': '0'}

                if selected != 'worker-1':
                    environment.update(READINESS_ROLE=selected, READINESS_SCENARIO='stopped', READINESS_LOG_STATUS='0')

                (caller_process, root) = self.launch(
                    r'''
acquisition_set_route system
first=0 second=0
acquisition_worker online status fixture:first grants application || first=$?
if [[ $NATIVE_CORRUPT_REMOVAL_ROLE == worker-1 ]]; then
    acquisition_worker online status fixture:second grants application || second=$?
fi
printf '%s %s\n' "$first" "$second" > "$STATE/callback-status"
return "$first"
''',
                    env=environment,
                )

                self.wait_marker(caller_process, root / 'native-control')
                observed = json.loads((root / 'native-control').read_text())
                anchor = observed['anchor']
                operation = pathlib.Path((root / 'scratch').read_text().strip())
                client = pathlib.Path((root / 'engine-client').read_text().split()[1]).parent

                # Unknown native retirement can leave pipe writers alive. Prove
                # caller exit and retained authority before rescuing that exact
                # test-owned group; only then drain the public streams.
                self.addCleanup(caller_process.communicate, timeout=5)

                self.addCleanup(self.rescue_native_removal, observed, caller_process.pid, operation, client)
                caller_process.wait(timeout=20)

                self.assertEqual(2, caller_process.returncode)
                self.assertEqual(['2 no'], (root / 'caller-exit').read_text().splitlines())
                self.assertEqual(expected, (root / 'callback-status').read_text())
                self.assertFalse((root / 'retired').exists())
                self.assertFalse((root / 'removal-attempts').exists())

                if selected == 'worker-1':
                    self.assertFalse((root / 'absence-probes').exists())
                else:
                    self.assertEqual(
                        [
                            '--all',
                            '--quiet',
                            '--no-trunc',
                            '--filter',
                            f'label=org.nmr-provider-tools.operation={operation.name}',
                        ],
                        (root / 'absence-probes').read_text().splitlines(),
                    )

                self.assertEqual([], list(root.glob('rm-*')))
                self.assertEqual(str(len(roles)), (root / 'counter').read_text())
                self.assertTrue(client.is_dir())
                self.assertTrue(pathlib.Path(observed['directory']).is_dir())
                self.assertEqual(anchor, observed['group'])
                self.assertEqual(caller_process.pid, observed['session'])
                self.assertEqual(['rm', '--force', '--volumes', f'{len(roles):064x}'], observed['command'][-4:])

                for index in range(1, len(roles) + 1):
                    identifier = f'{index:064x}'
                    receipt = operation / f'container-{index}.cid'

                    self.assertEqual((identifier + '\n').encode(), receipt.read_bytes())
                    self.assertEqual(receipt.read_bytes(), (operation / f'create-{index}').read_bytes())
                    self.assertTrue((root / f'live-{identifier}').is_file())

    def test_failed_worker_or_relay_removal_retains_dependencies_and_receipt(self):
        for (failed, forbidden) in (('worker-1', ('relay', 'gateway')), ('relay', ('gateway',))):
            with self.subTest(failed=failed):
                (caller_process, root) = self.launch(
                    'acquisition_set_route system; acquisition_worker online status fixture:local grants application',
                    env={'WORKER_STATUS': '0', 'FAIL_REMOVE': failed},
                )

                (stdout, stderr) = caller_process.communicate(timeout=20)

                # This fake-engine test deliberately creates unresolved owner
                # evidence; remove only its observed test operation artifacts.
                operation = pathlib.Path((root / 'scratch').read_text().strip())

                self.addCleanup(shutil.rmtree, operation, ignore_errors=True)

                match = re.search(
                    r'--config (/tmp/nmrnet-docker-client\.[^/]+)/config',
                    (root / 'engine-client').read_text()
                )

                if match:
                    self.addCleanup(shutil.rmtree, pathlib.Path(match.group(1)), ignore_errors=True)

                self.assertIsNotNone(match)
                self.assertTrue(pathlib.Path(match.group(1)).is_dir())
                self.assertTrue(operation.is_dir())

                for (index, role) in enumerate(('gateway', 'relay', 'worker-1'), 1):
                    identifier = f'{index:064x}'
                    receipt = operation / f'container-{index}.cid'

                    self.assertEqual((identifier + '\n').encode(), receipt.read_bytes())
                    self.assertEqual(receipt.read_bytes(), (operation / f'create-{index}').read_bytes())

                expected_live = [1, 2]

                if failed == 'worker-1':
                    expected_live.append(3)

                self.assertEqual(
                    {
                        f'live-{index:064x}'
                        for index in expected_live
                    },
                    {
                        live_marker_path.name
                        for live_marker_path in root.glob('live-*')
                    },
                )

                self.assertNotEqual(caller_process.returncode, 0, msg=(stdout, stderr))
                self.assertFalse((root / 'retired').exists(), msg=(stdout, stderr, list(root.iterdir())))
                self.assertEqual([f'{caller_process.returncode} no'], (root / 'caller-exit').read_text().splitlines())
                attempts = (root / 'removal-attempts').read_text().splitlines()
                expected_attempts = ['worker-1']

                if failed == 'relay':
                    expected_attempts.append('relay')

                self.assertEqual(expected_attempts, attempts)

                for role in forbidden:
                    self.assertNotIn(role, attempts)


if __name__ == "__main__":
    unittest.main()
