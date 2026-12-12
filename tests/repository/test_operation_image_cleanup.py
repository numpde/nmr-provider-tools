"""Completed operations delegate image cleanup after publishing and releasing their lease."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.container_guard import require_container

require_container()

from tests.repository.fixtures.hub import issued_hub  # ruffer: ignore[ruff-E402] -- After admission.
from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- After admission.


class OperationImageCleanupTests(unittest.TestCase):
    """Exercise the real operation owner with a recorded retirement command port."""

    def _run_operation(
        self,
        *,
        operation_kind: str,
        operation_profile: str = 'fixture',
        primary_status: int = 0,
        cleanup_status: int = 0,
        host_only: bool = False,
        effect_unresolved: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        fixture_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout_root = fixture_root / 'project'

        checkout_root.mkdir()
        hub_environment = issued_hub(self, checkout_root)
        owner_root = fixture_root / 'owner'
        owner_tools = owner_root / 'tools'
        owner_hub = owner_root / 'hub'

        owner_tools.mkdir(parents=True)
        owner_hub.mkdir()

        for source_filename in (
            'container_operation.sh',
            'docker_client.sh',
            'image_lifecycle.sh',
            'inference_native.sh',
        ):
            shutil.copyfile(ROOT / 'host/tools' / source_filename, owner_tools / source_filename)

        for source_filename in ('__init__.py', 'work.py'):
            shutil.copyfile(ROOT / 'host/hub' / source_filename, owner_hub / source_filename)

        (owner_tools / 'image_retirement.sh').write_text(r'''#!/bin/bash
set -euo pipefail
python3 -I -B - "$@" <<'PY'
import fcntl,json,os,sys
from pathlib import Path
root=Path(sys.argv[1])
descriptor=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
original=Path(os.environ['PROOF_PRIMARY_RUN'])
status=int(os.environ['PROOF_PRIMARY_STATUS'])
terminal=original.with_name(original.name.removesuffix('.in-progress')+('.failed' if status else ''))
request=json.loads((terminal/'inputs/request.json').read_text())
output=json.loads((terminal/request['output']).read_text())
with (root/'retirement-calls.jsonl').open('a') as calls:
    calls.write(json.dumps({'argv':sys.argv[1:],'run':terminal.name,'outcome':output['outcome']})+'\n')
print('fixture retirement command completed')
raise SystemExit(int(os.environ['PROOF_CLEANUP_STATUS']))
PY
''')

        operation_program = (
            '''set -euo pipefail
source "$1/container_operation.sh"
docker_client_prepare() {
    docker_client_directory=$PROOF_FIXTURE_ROOT/client
    mkdir -m 700 -- "$docker_client_directory"
    engine=(false)
}
docker_client_cleanup() { rmdir -- "$docker_client_directory"; }
git() {
    [[ $# == 5 && $1 == -C && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    printf 'a%.0s' {1..40}; printf '\n'''
            ''''
}
export NMR_SELECTED_DOCKER_ENDPOINT=unix:///captured.sock
record_output=result.json
if [[ $3 == build ]]; then record_output=images.json; fi
if [[ $5 == true ]]; then
    operation_begin --host "$2" "$3" "$4" "$record_output"
elif [[ $3 == anonymous ]]; then
    operation_begin "$2"
else
    operation_begin "$2" "$3" "$4" "$record_output"
fi
export PROOF_PRIMARY_RUN=$operation_record_run
if [[ $3 == build && $PROOF_PRIMARY_STATUS == 0 ]]; then
    printf 'sha256:%064d\n'''
            '''' 0 > "$operation_record_run/inputs/image.id"
    printf '["fixture:owned"]\n'''
            '''' > "$operation_record_run/inputs/image-tags.json"
    printf '[]\n'''
            '''' > "$operation_record_run/inputs/image-digests.json"
fi
if [[ $6 == true ]]; then operation_effect_pending=true; fi
export NMR_SELECTED_DOCKER_ENDPOINT=unix:///later-selection.sock
exit "$PROOF_PRIMARY_STATUS"
'''
        )

        operation_environment = (
            os.environ
            | hub_environment
            | {
                'PROOF_FIXTURE_ROOT': str(fixture_root),
                'PROOF_PRIMARY_STATUS': str(primary_status),
                'PROOF_CLEANUP_STATUS': str(cleanup_status),
            }
        )

        operation_process = subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
            [
                '/bin/bash',
                '-c',
                operation_program,
                'operation-cleanup-fixture',
                str(owner_tools),
                str(checkout_root),
                operation_kind,
                operation_profile,
                str(host_only).lower(),
                str(effect_unresolved).lower(),
            ],
            env=operation_environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        retained_paths = re.search(r'Kept operation (/\S+) and client (/\S+);', operation_process.stderr)

        if retained_paths is not None:
            for retained_path in retained_paths.groups():
                self.addCleanup(shutil.rmtree, retained_path, ignore_errors=True)

        return (operation_process, checkout_root)

    def test_eligible_operations_publish_and_release_before_using_the_captured_engine(self) -> None:
        """One cleanup sees a terminal record and obtains the released exclusive checkout lease."""

        for (operation_kind, operation_profile) in (
            ('build', 'worker'),
            ('test', 'fixture'),
            ('deployment', 'site/up'),
            ('deployment', 'site/down'),
        ):
            with self.subTest(operation=operation_kind, operation_profile=operation_profile):
                (operation_process, checkout_root) = self._run_operation(
                    operation_kind=operation_kind,
                    operation_profile=operation_profile
                )

                self.assertEqual(0, operation_process.returncode, operation_process.stderr)

                retirement_calls = [
                    json.loads(call_line)
                    for call_line in (checkout_root / 'retirement-calls.jsonl').read_text().splitlines()
                ]

                self.assertEqual(1, len(retirement_calls))
                self.assertEqual([str(checkout_root), 'unix:///captured.sock', 'true'], retirement_calls[0]['argv'])
                self.assertEqual('success', retirement_calls[0]['outcome'])
                self.assertNotIn('.in-progress', retirement_calls[0]['run'])

    def test_cleanup_failure_preserves_primary_success_and_failure(self) -> None:
        """Retirement has its own diagnostic and cannot replace the published primary status."""

        for primary_status in (0, 23, 143):
            with self.subTest(primary_status=primary_status):
                (operation_process, checkout_root) = self._run_operation(
                    operation_kind='test',
                    primary_status=primary_status,
                    cleanup_status=7,
                )

                self.assertEqual(primary_status, operation_process.returncode, operation_process.stderr)
                self.assertNotIn('fixture retirement command completed', operation_process.stdout)

                if primary_status:
                    self.assertFalse((checkout_root / 'retirement-calls.jsonl').exists())
                    continue

                self.assertIn('Automatic image retirement did not complete (status 7)', operation_process.stderr)

                retirement_calls = [
                    json.loads(call_line)
                    for call_line in (checkout_root / 'retirement-calls.jsonl').read_text().splitlines()
                ]

                self.assertEqual('failure' if primary_status else 'success', retirement_calls[0]['outcome'])
                run_directory = checkout_root / 'tmp' / retirement_calls[0]['run']

                self.assertIn(
                    'fixture retirement command completed',
                    (run_directory / 'logs/automatic-image-retirement.log').read_text(),
                )

    def test_observation_retirement_anonymous_and_host_scopes_do_not_trigger_image_effects(self) -> None:
        """Read commands, retirement itself and non-engine scopes keep their existing authority."""

        scope_cases = (
            ('deployment', 'site/status', False),
            ('deployment', 'site/config', False),
            ('deployment', 'site/logs', False),
            ('retire', 'images', False),
            ('anonymous', 'fixture', False),
            ('test', 'fixture', True),
        )

        for (operation_kind, operation_profile, host_only) in scope_cases:
            with self.subTest(operation=operation_kind, operation_profile=operation_profile, host_only=host_only):
                (operation_process, checkout_root) = self._run_operation(
                    operation_kind=operation_kind,
                    operation_profile=operation_profile,
                    host_only=host_only,
                )

                self.assertEqual(0, operation_process.returncode, operation_process.stderr)
                self.assertFalse((checkout_root / 'retirement-calls.jsonl').exists())

    def test_unconfirmed_primary_effect_prevents_image_cleanup(self) -> None:
        """A pending engine mutation keeps its record unfinished and blocks further effects."""
        (operation_process, checkout_root) = self._run_operation(operation_kind='test', effect_unresolved=True)

        self.assertNotEqual(0, operation_process.returncode)
        self.assertFalse((checkout_root / 'retirement-calls.jsonl').exists())
        self.assertEqual(1, len(list((checkout_root / 'tmp').glob('*_test.in-progress'))))
