"""Exercise the scheduled checker at its Compose, Make and desktop boundaries."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from operations.debian import check  # ruffer: ignore[ruff-E402] -- Container admission.


def target(lock: str) -> dict:
    """Declare a direct package whose transitive dependency can change."""
    return {'x-package': {'base': 'base', 'os-packages': {'lock': lock, 'packages': ['git']}}}


class DebianUpdatesTests(unittest.TestCase):
    """Scheduled work must finish independent checks and never apply a candidate."""

    def setUp(self) -> None:
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, DOCKER_CONTEXT='local', WHEELHOUSE='/pool', NETWORK_INTERFACE='system'))
        self.compose = Path('compose/images.yaml')
        self.compose.parent.mkdir()
        self.compose.write_bytes(b'x-build-targets: {}')
        self.stage = Path.cwd() / 'tmp' / 'example_lock'
        inputs = self.stage / 'inputs'
        inputs.mkdir(parents=True)
        self.previous = inputs / 'previous.lock'
        self.candidate = inputs / 'os-packages.lock'
        self.lock = {
            'base': 'base', 'architecture': 'amd64', 'packages': ['git'],
            'archives': {
                'git': {'version': '1', 'archive': 'debian'},
                'libexpat1': {'version': '2', 'archive': 'debian-security'},
            },
        }
        self.previous.write_text(json.dumps(self.lock))
        self.candidate.write_text(json.dumps(self.lock | {'snapshot': 'new'}))
        self.targets = {'hf': target('../runtime'), 'chf': target('../runtime'), 'test': target('../tests'), 'other': {}}
        self.output = self.enterContext(patch.object(check.subprocess, 'check_output', autospec=True))
        self.download = self.enterContext(patch.object(check.subprocess, 'check_call', autospec=True))
        self.notice = self.enterContext(patch.object(check.subprocess, 'run', autospec=True))
        self.delay = self.enterContext(patch.object(check.time, 'sleep', autospec=True))

    def stage_output(self, command, **kwargs):
        """Capture the same operation records consumed after Make releases the checkout."""
        if command[0] == 'docker':
            return json.dumps({'x-build-targets': self.targets})

        options = dict(argument.split('=', 1) for argument in command if '=' in argument)
        profile = options['PROFILE']
        snapshot = options['DEBIAN_SNAPSHOT']
        lock = self.targets[profile]['x-package']['os-packages']['lock']
        result = next(self.stages)
        if isinstance(result, BaseException):
            raise result

        (self.stage / 'result.json').write_text(json.dumps({
            'target': lock.removeprefix('../'),
            'sha256': hashlib.sha256(self.candidate.read_bytes()).hexdigest() if self.candidate.exists() else None,
        }))
        (self.stage / 'inputs/package.json').write_text(json.dumps({
            'snapshot': snapshot,
            'input_hashes': {'compose/images.yaml': hashlib.sha256(self.compose.read_bytes()).hexdigest()},
            'previous_lock_sha256': hashlib.sha256(self.previous.read_bytes()).hexdigest(),
        }))

        return result

    def scan(self, *results, only: str | None = None) -> int:
        """Supply stable stdout for each stage, independent of human progress messages."""
        self.stages = iter(results)
        self.output.side_effect = self.stage_output

        return check.main(only=only)

    def test_clean_runner_checks_every_distinct_lock_without_resolving_updates(self) -> None:
        self.output.side_effect = self.stage_output
        self.assertEqual(0, check.main(only='replay'))
        self.assertEqual(2, self.download.call_count)
        self.notice.assert_not_called()

    def test_terminal_comparison_reports_drift_without_a_desktop_or_retry(self) -> None:
        self.lock['archives']['libexpat1']['version'] = '3'
        self.candidate.write_text(json.dumps(self.lock))
        with redirect_stdout(StringIO()) as report:
            self.assertEqual(1, self.scan(str(self.stage), str(self.stage), only='freshness'))
        self.assertIn('libexpat1 2 → 3 (debian-security)', report.getvalue())
        self.assertIn(str(self.stage), report.getvalue())
        self.download.assert_not_called()
        self.notice.assert_not_called()
        self.delay.assert_not_called()

    def test_unchanged_snapshot_and_shared_lock_are_quiet(self) -> None:
        self.assertEqual(0, self.scan(str(self.stage), str(self.stage)))
        self.assertEqual(3, self.output.call_count)
        self.assertEqual(2, self.download.call_count)
        self.notice.assert_not_called()
        self.delay.assert_not_called()

    def test_unavailable_archive_cannot_hide_an_update_or_reuse_a_warm_pool(self) -> None:
        self.targets = {'test': target('../tests')}
        self.lock['archives']['git']['version'] = '3'
        self.candidate.write_text(json.dumps(self.lock))

        def fail_download(command):
            self.notice.assert_called_once()
            self.assertIn('packages/acquire-debian', command)
            pool, = [Path(option.split('=', 1)[1]) for option in command if option.startswith('WHEELHOUSE=')]
            self.assertNotEqual(Path('/pool'), pool)
            self.assertEqual([], list(pool.iterdir()))
            (pool / 'partial').touch()
            raise subprocess.CalledProcessError(1, command)

        self.download.side_effect = fail_download
        self.assertEqual(1, self.scan(str(self.stage)))
        self.assertEqual(2, self.download.call_count)
        self.notice.assert_called_once()
        self.assertIn('git 1 → 3', self.notice.call_args.args[0][-1])

    def test_failed_selection_retries_after_other_locks_and_keeps_security_notice(self) -> None:
        self.lock['archives']['libexpat1']['version'] = '3'
        self.candidate.write_text(json.dumps(self.lock))
        busy = subprocess.CalledProcessError(75, 'make')
        self.delay.side_effect = lambda seconds: self.notice.assert_called_once()
        self.assertEqual(1, self.scan(busy, str(self.stage), busy))
        commands = [call.args[0] for call in self.output.call_args_list[1:]]
        self.assertTrue(all('packages/stage' in command for command in commands))
        self.assertNotEqual(commands[0], commands[1])
        self.assertEqual(commands[0], commands[2])
        self.assertEqual(1, self.delay.call_count)
        self.assertIn('libexpat1 2 → 3 (debian-security)', self.notice.call_args.args[0][-1])
        self.assertEqual('2', json.loads(self.previous.read_bytes())['archives']['libexpat1']['version'])

    def test_transient_interruption_recovers_without_rechecking_success(self) -> None:
        interrupted = subprocess.CalledProcessError(-15, 'make')
        self.assertEqual(0, self.scan(str(self.stage), interrupted, str(self.stage)))
        self.notice.assert_not_called()

    def test_unreadable_selection_cannot_pass_with_no_updates(self) -> None:
        self.targets = {'test': target('../tests')}
        self.previous.write_bytes(b'{')
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))
        self.candidate.unlink()
        self.previous.write_text(json.dumps(self.lock))
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))

    def test_empty_predecessor_entry_cannot_look_like_an_absent_package(self) -> None:
        self.targets = {'test': target('../tests')}
        self.lock['archives']['extra'] = None
        self.previous.write_text(json.dumps(self.lock))
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))
        self.notice.assert_not_called()

    def test_replaced_candidate_cannot_hide_an_update(self) -> None:
        self.targets = {'test': target('../tests')}
        self.lock['archives']['git']['version'] = '3'

        def replace_after_stage(command, **kwargs):
            self.candidate.write_text(json.dumps(self.lock))
            result = self.stage_output(command, **kwargs)
            self.candidate.write_bytes(self.previous.read_bytes())
            return result

        self.stages = iter([str(self.stage), str(self.stage)])
        self.output.side_effect = replace_after_stage
        self.assertEqual(1, check.main())
        self.notice.assert_not_called()

    def test_new_declarations_between_discovery_and_stage_cannot_pass_as_unchanged(self) -> None:
        self.targets = {'test': target('../tests')}

        def edit_after_discovery(command, **kwargs):
            result = self.stage_output(command, **kwargs)
            if command[0] == 'docker':
                self.compose.write_bytes(b'x-build-targets: {added: {}}')
            return result

        self.stages = iter([str(self.stage), str(self.stage)])
        self.output.side_effect = edit_after_discovery
        self.assertEqual(1, check.main())
        self.notice.assert_not_called()

    def test_conflicting_owners_cannot_hide_behind_a_shared_lock(self) -> None:
        self.targets['hf']['x-package']['base'] = 'different'
        with self.assertRaisesRegex(ValueError, 'runtime'):
            self.scan()

    def test_changed_metadata_and_notification_failure_remain_visible(self) -> None:
        self.lock['archives']['git']['sha256'] = 'changed'
        self.candidate.write_text(json.dumps(self.lock))
        self.notice.side_effect = FileNotFoundError('notify-send')
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))
        self.assertEqual(2, self.notice.call_count)
        self.delay.assert_not_called()
        self.assertIn('git 1 archive metadata changed', self.notice.call_args.args[0][-1])
