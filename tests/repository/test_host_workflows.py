"""Completed build outputs inform menus; retained dependencies survive cleanup."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import os
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hub import work

from hub.work import (
    NoRetainedOutput,
    allocate_run,
    clean_runs,
    complete_run,
    install_timer,
    latest_output,
    publish_images,
    read_record,
    recent_profiles,
    recent_wheelhouses,
    require_settled_engine_runs,
    retained_run,
    timer_units,
    write_record,
)


class RetainedRunTests(unittest.TestCase):
    def test_unfinished_engine_operation_refuses_image_cleanup_regardless_of_iid(self):
        engine = 'unix:///selected.sock'

        for (operation, state) in (('build', 'missing'), ('build', 'complete'), ('acquire', 'partial'), ('lock', 'fifo')):
            with self.subTest(operation=operation, receipt=state):
                run = allocate_run(
                    self.root,
                    operation,
                    {'profile': 'provider', 'engine': engine, 'dependencies': []},
                    'output.json'
                )

                receipt = run / 'inputs/image-id'

                if state == 'complete':
                    receipt.write_text('sha256:' + 'a' * 64 + '\n')
                elif state == 'partial':
                    receipt.write_text('sha256:')
                elif state == 'fifo':
                    os.mkfifo(receipt, 0o600)

                with self.assertRaises(RuntimeError) as refusal:
                    require_settled_engine_runs(self.root, engine)

                self.assertEqual(f'Cannot retire images on {engine!r}: {run} is unfinished', str(refusal.exception))
                self.assertTrue(run.is_dir())
                complete_run(self.root, run, {'exit_status': 23}, 'failure')
                require_settled_engine_runs(self.root, engine)
                self.now += timedelta(seconds=1)

    def test_foreign_engine_does_not_block_but_unknown_legacy_engine_does(self):
        selected = 'unix:///selected.sock'

        allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': 'unix:///other.sock', 'dependencies': []},
            'images.json',
        )

        require_settled_engine_runs(self.root, selected)
        self.now += timedelta(seconds=1)

        unknown = allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': None, 'dependencies': []},
            'images.json'
        )

        with self.assertRaisesRegex(RuntimeError, str(unknown)):
            require_settled_engine_runs(self.root, selected)

    def test_lost_request_refuses_retirement_without_reinterpreting_the_run(self):
        engine = 'unix:///selected.sock'

        run = allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': engine, 'dependencies': []},
            'images.json'
        )

        (run / 'inputs/request.json').unlink()

        with self.assertRaises(FileNotFoundError):
            require_settled_engine_runs(self.root, engine)

        self.assertTrue(run.is_dir())

    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.now = datetime(2026, 12, 2, tzinfo=UTC)

        clock = self.enterContext(patch('hub.work.datetime', wraps=datetime))
        clock.now.side_effect = lambda _zone: self.now

    def publish(self, profile='provider', dependencies=()):
        request = {'profile': profile, 'engine': 'unix:///fixture.sock', 'dependencies': list(dependencies)}

        with retained_run(self.root, 'build', request, 'images.json') as run:
            (run / 'inputs/payload').write_text('captured build input')
            (run / 'logs/build.log').write_text('build output')
            write_record(run / 'images.json', {'images': [{'tag': profile, 'id': 'sha256:fixture'}]})

        self.now += timedelta(seconds=1)

        return run.with_name(run.name.removesuffix('.in-progress'))

    def test_date_ordered_successes_supply_actual_output_suggestions(self):
        first = self.publish()
        second = self.publish('worker-cpu')

        self.assertRegex(first.name, r'^20261202-000000-000000_build$')
        self.assertLess(first.name, second.name)
        self.assertEqual(read_record(second / 'images.json')['outcome'], 'success')
        self.assertEqual(recent_profiles(self.root), ['worker-cpu', 'provider'])

    def test_lost_client_keeps_inputs_unpublished_and_protected(self):
        selected = self.publish()

        with self.assertRaisesRegex(RuntimeError, 'lost engine client'):
            with retained_run(
                self.root,
                'build',
                {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': []},
                'images.json',
            ) as unfinished:
                (unfinished / 'inputs/payload').write_text('engine may still read this')
                raise RuntimeError('lost engine client')

        clean_runs(self.root, now=self.now + timedelta(days=100))
        self.assertTrue(unfinished.exists())
        self.assertTrue(selected.exists())
        self.assertEqual(recent_profiles(self.root), ['provider'])

    def test_completion_order_controls_suggestions_and_selected_run_protection(self):
        request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}

        with retained_run(self.root, 'build', request, 'images.json') as slow:
            self.now += timedelta(seconds=1)
            fast = self.publish()
            worker = self.publish('worker-cpu')

            write_record(slow / 'images.json', {'images': [{'tag': 'provider', 'id': 'sha256:slow'}]})

        slow = slow.with_name(slow.name.removesuffix('.in-progress'))

        self.assertLess(slow.name, fast.name)
        self.assertEqual(recent_profiles(self.root), ['provider', 'worker-cpu'])
        (path, facts) = latest_output(self.root, 'build', 'unix:///fixture.sock', 'provider')

        self.assertEqual(path, slow / 'images.json')
        self.assertEqual(facts['images'][0]['id'], 'sha256:slow')
        clean_runs(self.root, now=self.now + timedelta(days=31))
        self.assertTrue(slow.exists())
        self.assertTrue(worker.exists())
        self.assertFalse(fast.exists())

    def test_obsolete_payload_expires_then_whole_run_is_removed(self):
        old = self.publish()
        self.now += timedelta(days=8)

        with patch('hub.work.clean_runs'):
            current = self.publish()

        self.assertTrue((old / 'inputs/payload').exists())
        clean_runs(self.root, now=self.now - timedelta(microseconds=1))
        self.assertTrue((current / 'inputs/payload').exists())

        self.assertFalse((old / 'inputs/payload').exists())
        self.assertTrue((old / 'inputs/request.json').exists())
        self.assertTrue((old / 'logs/build.log').exists())
        legacy = self.root / 'tmp/older-layout'

        legacy.mkdir()
        clean_runs(self.root, now=self.now + timedelta(days=31))
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())
        self.assertTrue(legacy.exists())

    def test_selected_output_protects_dependencies_transitively(self):
        first = self.publish()
        self.now += timedelta(days=20)
        second = self.publish(dependencies=[first.name])
        self.now += timedelta(days=20)
        third = self.publish(dependencies=[second.name])

        clean_runs(self.root, now=self.now + timedelta(days=100))

        for run in (first, second, third):
            self.assertTrue((run / 'inputs/payload').exists())

    def test_linked_inputs_block_cleanup_without_touching_external_data(self):
        old = self.publish()
        current = self.publish()
        external = self.root / 'external-inputs'

        (current / 'inputs').rename(external)
        (current / 'inputs').symlink_to(external, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, 'real operator-owned directory'):
            clean_runs(self.root, now=self.now + timedelta(days=40))

        self.assertTrue(old.exists())
        self.assertEqual((external / 'payload').read_text(), 'captured build input')

    def test_missing_dependency_blocks_the_entire_sweep(self):
        old = self.publish()
        current = self.publish()
        path = current / 'inputs/request.json'

        write_record(path, read_record(path) | {'dependencies': ['missing-run']})

        with self.assertRaisesRegex(ValueError, 'requires missing run'):
            clean_runs(self.root, now=self.now + timedelta(days=40))

        self.assertTrue(old.exists())

    def test_profile_prompt_uses_success_recency_with_static_allowed_choices(self):
        self.publish('worker-cpu')
        self.publish('not-an-allowed-profile')
        result = self.prompt('PROFILE', 'provider worker-cpu worker-cuda')

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'selected').read_text().strip(), 'worker-cpu')
        self.assertNotIn('not-an-allowed-profile', result.stdout)

    def prompt(self, name, choices):
        make = self.root / 'make'

        make.mkdir()
        source = Path(work.__file__).resolve().parents[1]

        (make / 'tools').mkdir()
        (make / 'hub').mkdir()
        shutil.copyfile(source / 'tools/operator.sh', make / 'tools/operator.sh')
        shutil.copyfile(source / 'hub/work.py', make / 'hub/work.py')
        shutil.copyfile(source / 'hub/__init__.py', make / 'hub/__init__.py')

        result = subprocess.run(
            [
                'script',
                '--quiet',
                '--return',
                '--command',
                shlex.join(
                    [
                        'bash',
                        '-eu',
                        '-c',
                        'source "$1" "$2"; choose "$3" "$4" > "$5"',
                        'bash',
                        str(make / 'tools/operator.sh'),
                        str(self.root),
                        name,
                        choices,
                        str(self.root / 'selected'),
                    ]
                ),
                '/dev/null',
            ],
            input='1\n',
            text=True,
            capture_output=True,
            env={'PATH': str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin', 'REPRO_EXPLICIT_INPUTS': ''},
            timeout=10,
        )

        return result

    def test_cache_suggestions_are_bounded_actual_successes_and_never_write_history(self):
        engine = 'unix:///fixture.sock'

        for number in range(7):
            wheelhouse = f'/cache {number}'  # machine-string: Each cache-path fixture includes a literal space to exercise menu forwarding.
            request = {'profile': 'provider', 'engine': engine, 'dependencies': [], 'wheelhouse': wheelhouse}
            run = allocate_run(self.root, 'acquire', request, 'wheelhouse.json')

            complete_run(self.root, run, {'artifacts': ['fixture.whl']}, 'success')
            self.now += timedelta(seconds=1)

        unfinished = allocate_run(self.root, 'acquire', request | {'wheelhouse': '/unconfirmed'}, 'wheelhouse.json')

        self.assertTrue(unfinished.is_dir())
        self.assertEqual(['/cache 6', '/cache 5', '/cache 4', '/cache 3', '/cache 2'], recent_wheelhouses(self.root))
        outside = self.root / 'outside-history'

        outside.mkdir()
        sentinel = outside / 'WHEELHOUSE'

        sentinel.write_text('operator-owned history\n')
        (self.root / 'tmp/inputs').symlink_to(outside, target_is_directory=True)
        result = self.prompt('WHEELHOUSE', '')

        self.assertEqual(0, result.returncode, msg=result.stderr)
        self.assertEqual('/cache 6', (self.root / 'selected').read_text().strip())
        self.assertNotIn('/unconfirmed', result.stdout)
        self.assertEqual('operator-owned history\n', sentinel.read_text())

    def test_daily_timer_uses_this_checkout_and_preserves_other_definitions(self):
        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run') as execute,
        ):
            install_timer(self.root)
            install_timer(self.root)

        units = self.root / '.config/systemd/user'
        timer = next(units.glob('*.timer'))

        self.assertIn('OnCalendar=daily\n'
            'Persistent=true',
            timer.read_text())

        service = next(units.glob('*.service'))

        self.assertIn(str(self.root / 'hub/bootstrap/acquisition_tool/maintain_source.sh'), service.read_text())
        self.assertIn('"exec" "--root"', service.read_text())
        self.assertIn('"XDG_DATA_HOME=', service.read_text())
        self.assertEqual(execute.call_args_list[-1].args[0], ['systemctl', '--user', 'enable', '--now', timer.name])
        service.write_text('operator-owned replacement')

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run') as execute,
        ):
            with self.assertRaises(FileExistsError):
                install_timer(self.root)

        execute.assert_not_called()
        self.assertEqual(service.read_text(), 'operator-owned replacement')

    def test_other_writers_cannot_replace_trusted_run_directories(self):
        self.publish()
        (self.root / 'tmp').chmod(0o777)

        with self.assertRaisesRegex(ValueError, 'only the operator'):
            clean_runs(self.root)

    def test_timer_arguments_preserve_literal_systemd_special_characters(self):
        unusual = self.root / 'repo $literal%"\\path'
        service = next(value for (name, value) in timer_units(unusual).items() if name.endswith('.service'))

        self.assertIn('$$literal%%\\"\\\\path', service)

    def cli_repository(self):
        repository = self.root / 'consumer'

        (repository / 'make').mkdir(parents=True)
        script = repository / 'make/work.py'

        shutil.copyfile(Path(work.__file__).resolve(), script)
        environment = {'PATH': str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin'}

        return (repository, script, environment)

    def run_cli(self, script, environment, *arguments, check=True):
        return subprocess.run(
            [sys.executable, '-B', str(script), '--root', str(self.root / 'consumer'), *arguments],
            capture_output=True,
            text=True,
            check=check,
            env=environment,
            timeout=3,
        )

    def test_bash_binding_publishes_exact_iid_without_changing_stdout_contract(self):
        (repository, script, environment) = self.cli_repository()

        begin = self.run_cli(
            script,
            environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        run = Path(begin.stdout.strip())

        self.assertEqual(read_record(run / 'inputs/request.json')['revision'], 'a' * 40)
        (run / 'inputs/build').mkdir()
        receipt = run / 'inputs/build/image-id'
        identity = 'sha256:' + 'a' * 64

        receipt.write_text(identity + '\n')

        result = self.run_cli(
            script,
            environment,
            'publish',
            str(run),
            '--image-id-file',
            str(receipt),
            '--tag',
            'provider:inputs-original',
            '--tag',
            'provider:local',
        )

        self.assertEqual(result.stdout, '')
        self.assertFalse(run.exists())
        completed = run.with_name(run.name.removesuffix('.in-progress'))

        self.assertEqual(
            read_record(completed / 'images.json')['images'],
            [{'id': identity, 'tag': 'provider:inputs-original'}, {'id': identity, 'tag': 'provider:local'}],
        )

        self.assertEqual(recent_profiles(repository), ['provider'])

        result = self.run_cli(
            script,
            environment,
            'output',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
        )

        self.assertEqual(result.stdout, str(completed / 'images.json') + '\n')

    def test_output_selection_never_borrows_another_scope_or_unfinished_run(self):
        self.publish()

        for (operation, engine, profile) in (
            ('prepare', 'unix:///fixture.sock', 'provider'),
            ('build', 'unix:///other.sock', 'provider'),
            ('build', 'unix:///fixture.sock', 'worker-cpu'),
        ):
            with self.subTest(operation=operation, engine=engine, profile=profile):
                with self.assertRaisesRegex(NoRetainedOutput, 'no successful retained run'):
                    latest_output(self.root, operation, engine, profile)

        request = {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        run = allocate_run(self.root, 'build', request, 'images.json')

        with self.assertRaises(NoRetainedOutput):
            latest_output(self.root, 'build', request['engine'], request['profile'])

        complete_run(self.root, run, {'exit_status': 23}, 'failure')

        with self.assertRaises(NoRetainedOutput):
            latest_output(self.root, 'build', request['engine'], request['profile'])

    def test_bash_begin_requires_the_owners_captured_revision_before_effects(self):
        (repository, script, environment) = self.cli_repository()

        arguments = [
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
        ]

        for revision in ([], ['--revision', 'not-a-commit']):
            result = self.run_cli(script, environment, *arguments, *revision, check=False)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn('revision', result.stderr)
            self.assertFalse((repository / 'tmp').exists())

    def test_missing_retained_record_is_not_an_absent_output_scope(self):
        completed = self.publish()

        (completed / 'images.json').unlink()

        with self.assertRaises(FileNotFoundError):
            latest_output(self.root, 'build', 'unix:///fixture.sock', 'provider')

    def test_bash_nonimage_owner_completes_its_declared_actual_output(self):
        (repository, script, environment) = self.cli_repository()

        begun = self.run_cli(
            script,
            environment,
            'begin',
            '--operation',
            'acquire',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'wheelhouse.json',
            '--revision',
            'a' * 40,
        )

        run = Path(begun.stdout.strip())
        facts = {'artifact_entries': [{'filename': 'fixture.whl', 'sha256': 'a' * 64}]}

        write_record(run / 'wheelhouse.json', facts)
        result = self.run_cli(script, environment, 'complete', str(run))

        self.assertEqual(result.stdout, '')
        (path, published) = latest_output(repository, 'acquire', 'unix:///fixture.sock', 'provider')

        self.assertEqual(path.name, 'wheelhouse.json')
        self.assertEqual(published['artifact_entries'], facts['artifact_entries'])
        self.assertEqual(recent_profiles(repository), ['provider'])

    def test_nonimage_completion_refuses_missing_malformed_or_fifo_outputs(self):
        (_repository, script, environment) = self.cli_repository()

        for state in ('missing', 'malformed', 'fifo'):
            with self.subTest(state=state):
                begun = self.run_cli(
                    script,
                    environment,
                    'begin',
                    '--operation',
                    'check',
                    '--profile',
                    'provider',
                    '--engine',
                    'unix:///fixture.sock',
                    '--output',
                    'wheelhouse.json',
                    '--revision',
                    'a' * 40,
                )

                run = Path(begun.stdout.strip())

                if state == 'malformed':
                    (run / 'wheelhouse.json').write_text('not JSON')
                elif state == 'fifo':
                    os.mkfifo(run / 'wheelhouse.json', 0o600)

                result = self.run_cli(script, environment, 'complete', str(run), check=False)

                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(run.is_dir())

    def test_image_build_requires_iid_publication_and_explicit_untagged_choice(self):
        (_repository, script, environment) = self.cli_repository()

        begun = self.run_cli(
            script,
            environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'test-input',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        run = Path(begun.stdout.strip())

        write_record(run / 'images.json', {'images': []})
        rejected = self.run_cli(script, environment, 'complete', str(run), check=False)

        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('builder IID receipt', rejected.stderr)
        receipt = run / 'inputs/image-id'

        receipt.write_text('sha256:' + 'a' * 64)
        result = self.run_cli(script, environment, 'publish', str(run), '--image-id-file', str(receipt), '--untagged')

        self.assertEqual(result.stdout, '')
        completed = run.with_name(run.name.removesuffix('.in-progress'))

        self.assertEqual(read_record(completed / 'images.json')['images'], [{'id': 'sha256:' + 'a' * 64, 'tag': None}])

    def test_invalid_iid_stays_unfinished_until_existing_owner_confirms_failure(self):
        (repository, script, environment) = self.cli_repository()

        begin = self.run_cli(
            script,
            environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        run = Path(begin.stdout.strip())
        receipt = run / 'inputs/image-id'

        receipt.write_text('invalid identity\n')

        result = self.run_cli(
            script,
            environment,
            'publish',
            str(run),
            '--image-id-file',
            str(receipt),
            '--tag',
            'provider:local',
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('must contain one image ID', result.stderr)
        self.assertTrue(run.exists())
        self.assertEqual(recent_profiles(repository), [])
        result = self.run_cli(script, environment, 'fail', str(run), '--exit-status', '23')

        self.assertEqual(result.stdout, '')
        failed = run.with_name(run.name.removesuffix('.in-progress') + '.failed')
        record = read_record(failed / 'images.json')

        self.assertEqual((record['outcome'], record['exit_status']), ('failure', 23))

    def test_another_operations_iid_cannot_be_claimed_as_this_output(self):
        request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        run = allocate_run(self.root, 'build', request, 'images.json')
        foreign = self.root / 'other-image-id'

        foreign.write_text('sha256:' + 'a' * 64)

        with self.assertRaisesRegex(ValueError, 'must belong to'):
            publish_images(self.root, run, foreign, ['provider:local'])

        self.assertTrue(run.exists())
        self.assertEqual(recent_profiles(self.root), [])

    def test_iid_whitespace_is_not_silently_normalized(self):
        request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        run = allocate_run(self.root, 'build', request, 'images.json')
        receipt = run / 'inputs/image-id'

        for raw in (
            ' sha256:' + 'a' * 64,
            'sha256:' + 'a' * 64 + '\n'
                '\n',
            'sha256:' + 'a' * 64 + '\t',
            'sha256:' + 'a' * 64 + '\r\n',
        ):
            with self.subTest(raw=raw):
                receipt.write_text(raw)

                with self.assertRaisesRegex(ValueError, 'one image ID'):
                    publish_images(self.root, run, receipt, ['provider:local'])

        self.assertTrue(run.exists())

    def test_image_publication_cannot_replace_another_operation_output(self):
        request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        run = allocate_run(self.root, 'lock', request, 'lock.json')
        receipt = run / 'inputs/image-id'

        receipt.write_text('sha256:' + 'a' * 64)

        with self.assertRaisesRegex(ValueError, 'build run declaring images.json'):
            publish_images(self.root, run, receipt, ['provider:local'])

        self.assertTrue(run.exists())

    def test_fifo_records_and_iid_receipts_are_refused_without_blocking(self):
        (_repository, script, environment) = self.cli_repository()

        for kind in ('record', 'iid'):
            with self.subTest(kind=kind):
                begin = self.run_cli(
                    script,
                    environment,
                    'begin',
                    '--operation',
                    'build',
                    '--profile',
                    'provider',
                    '--engine',
                    'unix:///fixture.sock',
                    '--output',
                    'images.json',
                    '--revision',
                    'a' * 40,
                )

                run = Path(begin.stdout.strip())

                if kind == 'record':
                    path = run / 'inputs/request.json'

                    path.unlink()
                    arguments = ['profiles']
                    expected = 'operator-owned regular file'
                else:
                    path = run / 'inputs/image-id'
                    arguments = ['publish', str(run), '--image-id-file', str(path), '--tag', 'provider:local']
                    expected = 'bounded operator-owned IID receipt'

                os.mkfifo(path, 0o600)
                result = self.run_cli(script, environment, *arguments, check=False)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertIn(str(path), result.stderr)

    def test_terminal_timestamp_cannot_be_reallocated_before_effects(self):
        for outcome in ('success', 'failure'):
            with self.subTest(outcome=outcome):
                root = self.root / outcome

                root.mkdir()
                request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
                run = allocate_run(root, 'build', request, 'images.json')

                complete_run(root, run, {'images': []}, outcome)

                with self.assertRaisesRegex(FileExistsError, 'already allocated'):
                    allocate_run(root, 'build', request, 'images.json')

                self.assertFalse(run.exists())
