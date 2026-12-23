"""Exercise the scheduled checker at its Compose, Make and desktop boundaries."""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir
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
        self.targets = {'hf': target('runtime'), 'chf': target('runtime'), 'test': target('tests'), 'other': {}}
        self.output = self.enterContext(patch.object(check.subprocess, 'check_output', autospec=True))
        self.notice = self.enterContext(patch.object(check.subprocess, 'run', autospec=True))
        self.delay = self.enterContext(patch.object(check.time, 'sleep', autospec=True))

    def scan(self, *results) -> int:
        """Supply stable stdout for each stage, independent of human progress messages."""
        self.output.side_effect = [json.dumps({'x-build-targets': self.targets}), *results]

        return check.main()

    def test_unchanged_snapshot_and_shared_lock_are_quiet(self) -> None:
        self.assertEqual(0, self.scan(str(self.stage), str(self.stage)))
        self.assertEqual(3, self.output.call_count)
        self.notice.assert_not_called()
        self.delay.assert_not_called()

    def test_failed_selection_retries_after_other_locks_and_keeps_security_notice(self) -> None:
        self.lock['archives']['libexpat1']['version'] = '3'
        self.candidate.write_text(json.dumps(self.lock))
        busy = subprocess.CalledProcessError(75, 'make')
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
        self.targets = {'test': target('tests')}
        self.previous.write_bytes(b'{')
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))
        self.candidate.unlink()
        self.previous.write_text(json.dumps(self.lock))
        self.assertEqual(1, self.scan(str(self.stage), str(self.stage)))

    def test_conflicting_owners_cannot_hide_behind_a_shared_lock(self) -> None:
        self.targets['hf']['x-package']['base'] = 'different'
        with self.assertRaisesRegex(ValueError, 'runtime'):
            self.scan()

    def test_changed_metadata_and_notification_failure_remain_visible(self) -> None:
        self.targets = {'test': target('tests')}
        self.lock['archives']['git']['sha256'] = 'changed'
        self.candidate.write_text(json.dumps(self.lock))
        self.notice.side_effect = FileNotFoundError('notify-send')
        with self.assertRaises(FileNotFoundError):
            self.scan(str(self.stage))

        self.assertIn('git 1 archive metadata changed', self.notice.call_args.args[0][-1])
