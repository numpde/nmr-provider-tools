"""Reviewed lock application selects matching intent without execution prerequisites."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from tools.container_guard import require_container

if TYPE_CHECKING:
    from collections.abc import Callable

require_container()

from hub import (
    artifacts,
    complete_environment,
    work,
)  # ruffer: ignore[ruff-E402] -- Container admission.

from tests.repository.fixtures.hub import issued_hub  # ruffer: ignore[ruff-E402] -- Container admission.


class PackageApplicationTests(unittest.TestCase):
    """Keep selection and application on the same exact captured environment."""

    def setUp(self) -> None:
        self.checkout_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine_endpoint = 'unix:///fixture.sock'
        self.base_reference = 'docker.io/library/python:fixture@sha256:' + 'a' * 64

        (self.checkout_root / 'compose').mkdir()

        self.declaration = {
            'project': 'pyproject.toml',
            'lock': 'wheelhouse.lock',
            'base': self.base_reference,
            'groups': [],
        }

        (self.checkout_root / 'pyproject.toml').write_text(
            '[project]\n'
            'name="fixture"\n'
            'version="1.0"\n'
            'dependencies=[]\n'
        )

        (self.checkout_root / 'wheelhouse.lock').write_bytes(b'previous reviewed bytes')

    def test_failed_offline_check_explains_recovery_without_publishing_worker_text(self) -> None:
        """Build and direct checks must stop before any offline installation."""

        program = r"""set -euo pipefail
source "$1/package.sh"
package_run=$PWD package_stage=$PWD/inputs package_base=fixture package_user=1:1 package_pool=/pool
operation_diagnostic="Earlier evidence. "
operation_worker_container_status=0
worker_exit=$3
trap 'printf "%s" "$operation_diagnostic"' EXIT
operation_run() {
    echo PRIVATE-WORKER-DETAIL >&2
    if [[ $worker_exit != unknown ]]; then operation_worker_container_status=$worker_exit; fi
    if [[ $worker_exit == 0 ]]; then operation_diagnostic+='Client failed after worker success.'; fi
    return 17
}
package_project() { exit 99; }
"$2"
"""
        tools = Path(__file__).resolve().parents[2] / 'host/tools'

        (self.checkout_root / 'logs').mkdir()
        (self.checkout_root / 'inputs').mkdir()

        for (command, selector, worker_exit) in (
            ('package_check', 'profile', '17'),
            ('package_check', 'profile', '0'),
            ('package_install', 'test-environment.profile', '17'),
            ('package_check', 'standalone', 'unknown'),
        ):
            with self.subTest(command=command, selector=selector, worker_exit=worker_exit):
                declaration = self.checkout_root / 'inputs/compose.json'
                test_profile = self.checkout_root / 'inputs/test-environment.profile'
                if selector != 'standalone':
                    declaration.touch()
                if selector == 'test-environment.profile':
                    test_profile.touch()

                result = subprocess.run(
                    ['/bin/bash', '-c', program, 'bash', str(tools), command, worker_exit],
                    cwd=self.checkout_root,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(17, result.returncode, result.stderr)
                self.assertIn('Earlier evidence.', result.stdout)
                declaration.unlink(missing_ok=True)
                test_profile.unlink(missing_ok=True)
                self.assertNotIn('PRIVATE-WORKER-DETAIL', result.stdout + result.stderr)
                self.assertIn('PRIVATE-WORKER-DETAIL', (self.checkout_root / 'logs/check.log').read_text())
                self.assertFalse((self.checkout_root / 'inputs/checked.json').exists())

                if worker_exit == '0':
                    self.assertIn('Client failed after worker success.', result.stdout)
                    self.assertNotIn('packages/acquire', result.stdout)
                    self.assertNotIn('WHEELHOUSE', result.stdout)
                    continue

                self.assertIn('logs/check.log', result.stdout)
                self.assertIn('inputs/request.json', result.stdout)
                self.assertIn('WHEELHOUSE', result.stdout)
                self.assertIn('NETWORK_INTERFACE', result.stdout)
                if selector == 'standalone':
                    self.assertNotIn('make packages/acquire', result.stdout)
                    self.assertIn('make help', result.stdout)
                    self.assertIn('recipe', result.stdout)
                else:
                    self.assertIn('make packages/acquire', result.stdout)
                    self.assertIn(selector, result.stdout)

    def test_capture_preserves_caller_directory_after_captured_source_is_removed(self) -> None:
        captured_source = self.checkout_root / 'captured-source'

        captured_source.mkdir()
        operation_run = self.checkout_root / 'operation'

        (operation_run / 'inputs').mkdir(parents=True)
        trace = self.checkout_root / 'capture.argv'
        tools_root = Path(__file__).resolve().parents[2] / 'host/tools'

        program = r'''set -euo pipefail
source "$1/package.sh"
operation_record_run=$2
captured_source=$3
capture_trace=$4
package_project() {
    [[ $2 == "$captured_source" && $3 == "$operation_record_run" ]]
    if [[ $1 == capture ]]; then printf '%s\n' "$2" > "$capture_trace"; fi
}
package_capture apply "$3" -
rm -rf -- "$3"
exec bash -c 'pwd -P'
'''

        completed = subprocess.run(
            ['bash', '-c', program, 'bash', str(tools_root), str(operation_run), str(captured_source), str(trace)],
            cwd=self.checkout_root,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(str(self.checkout_root), completed.stdout.strip())
        self.assertEqual(str(captured_source), trace.read_text().strip())

    def declare(self, operation_run: Path, profile: str, declaration: dict) -> None:
        """Use the same relative Compose paths as an authored package profile."""
        package = dict(declaration)

        for name in ('project', 'lock', 'constraints'):
            if name in package:
                package[name] = '../' + package[name]

        work.write_record(
            operation_run / 'inputs/compose.json',
            {'x-build-targets': {profile: {'x-package': package}}},
        )

    def capture(
        self,
        *,
        operation: str,
        profile: str = 'alias',
        declaration: dict | None = None,
        engine: str | None = None
    ) -> Path:
        """Capture only real intent with deliberately absent workers and wheel pool."""

        operation_run = work.allocate_run(
            self.checkout_root,
            operation,
            {'profile': profile, 'engine': engine or self.engine_endpoint, 'dependencies': []},
            'result.json',
        )

        self.declare(operation_run, profile, self.declaration if declaration is None else declaration)

        complete_environment.capture_package(
            repository_root=self.checkout_root,
            operation_run=operation_run,
            wheel_pool=self.checkout_root / 'nonexistent-pool',
            package_action='apply',
            selection_arguments=['--profile', profile],
        )

        return operation_run

    def stage(self, contents: bytes = b'new reviewed bytes', *, profile: str = 'original') -> str:
        """Publish an opaque exact lock result with its captured dependency intent."""
        operation_run = self.capture(operation='lock', profile=profile)

        inputs = operation_run / 'inputs'
        pin = {'version': '1.2.3', 'archive_sha256': 'a' * 64, 'manifest_sha256': 'b' * 64}
        request = inputs / 'request.json'
        work.write_record(request, work.read_record(request) | {'hub': pin})
        (inputs / 'hub').mkdir()
        (inputs / 'wheelhouse.pyz').write_bytes(b'resolver')
        work.write_record(inputs / 'tool.json', {'sha256': hashlib.sha256(b'resolver').hexdigest()})
        (inputs / 'wheelhouse.lock').write_bytes(contents)

        completed_run = work.complete_run(
            self.checkout_root,
            operation_run,
            {'sha256': hashlib.sha256(contents).hexdigest(), 'target': 'wheelhouse.lock'},
            'success',
        )

        retained = completed_run / 'inputs'
        self.assertFalse((retained / 'hub').exists())
        self.assertFalse((retained / 'wheelhouse.pyz').exists())
        self.assertTrue((retained / 'tool.json').is_file())

        return completed_run.name

    def test_discovery_ignores_other_lock_producers_in_the_same_checkout(self) -> None:
        """An older runner lock has no package stage and must not block a reviewed application."""
        other = work.allocate_run(
            self.checkout_root,
            'lock',
            {'profile': 'runner', 'engine': self.engine_endpoint, 'dependencies': []},
            'lock.json',
        )
        work.complete_run(self.checkout_root, other, {'action': 'write', 'sha256': 'a' * 64}, 'success')
        selected = self.stage()
        pending = self.capture(operation='lock-apply')

        self.assertEqual(
            [selected],
            complete_environment.reviewed_lock_choices(repository_root=self.checkout_root, operation_run=pending),
        )

    def test_alias_profiles_share_one_stage_and_reapplication_preserves_the_file(self) -> None:
        """The complete environment owns the lock, and convergence repeats no write."""
        selected_stage = self.stage()
        operation_run = self.capture(operation='lock-apply')
        captured_inputs = operation_run / 'inputs'

        self.assertFalse((captured_inputs / 'base.txt').exists())
        self.assertFalse((captured_inputs / 'tool.json').exists())
        self.assertNotIn('wheelhouse', work.read_record(captured_inputs / 'request.json'))

        self.assertEqual(
            [selected_stage],
            complete_environment.reviewed_lock_choices(repository_root=self.checkout_root, operation_run=operation_run),
        )

        complete_environment.apply_lock(
            repository_root=self.checkout_root,
            operation_run=operation_run,
            selected_run=selected_stage
        )

        self.assertTrue(work.read_record(operation_run / 'result.json')['changed'])
        lock_path = self.checkout_root / 'wheelhouse.lock'
        original_identity = (lock_path.stat().st_ino, lock_path.stat().st_mtime_ns)
        repeat_run = self.capture(operation='lock-apply')

        complete_environment.apply_lock(
            repository_root=self.checkout_root,
            operation_run=repeat_run,
            selected_run=selected_stage
        )

        self.assertFalse(work.read_record(repeat_run / 'result.json')['changed'])
        self.assertEqual(original_identity, (lock_path.stat().st_ino, lock_path.stat().st_mtime_ns))
        self.assertEqual(b'new reviewed bytes', lock_path.read_bytes())

    def test_only_a_missing_tool_requires_acquisition(self) -> None:
        """A corrupt cache must stop before any worker receives write access."""
        self.base_reference = 'sha256:' + 'c' * 64

        (owner_root, run_make) = self.package_commands()
        wheel_pool = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cached_tool = wheel_pool / 'wheelhouse.pyz'
        tool_arguments = ('packages/tool', f'WHEELHOUSE={wheel_pool}')

        (self.checkout_root / 'builds').mkdir()

        work.write_record(
            self.checkout_root / 'builds/wheelhouse-release.json',
            {'name': cached_tool.name, 'url': 'https://example.invalid/tool', 'sha256': hashlib.sha256(b'pinned').hexdigest()},
        )

        missing_tool = run_make(*tool_arguments)

        self.assertNotEqual(0, missing_tool.returncode)
        self.assertIn('NETWORK_INTERFACE', missing_tool.stderr)
        failed_run = next((self.checkout_root / 'tmp').glob('*_tool.failed'))

        self.assertIn('inputs/tool-missing.json', missing_tool.stderr)
        self.assertEqual([cached_tool.name], work.read_record(failed_run / 'inputs/tool-missing.json'))

        with (self.checkout_root / 'pyproject.toml').open('a') as project_file:
            project_file.write('[tool.wheelhouse.sources.fixture]\n' 'sha256="' + 'a' * 64 + '"\n')

        (owner_root / 'tools/acquire.sh').write_text(r"""
set -eu
inputs=${5%/logs/*}/inputs
if [[ ${!#} == tool-download ]]; then
    printf pinned > "$inputs/tool-scratch/wheelhouse.pyz"
else
    cmp "$inputs/wheelhouse.pyz" <(printf pinned)
fi
printf 'retired\n' > "$5"
""")

        prepare_arguments = ('packages/prepare', f'WHEELHOUSE={wheel_pool}', 'NETWORK_INTERFACE=system')
        cold_prepare = run_make(*prepare_arguments)

        self.assertEqual(0, cold_prepare.returncode, cold_prepare.stderr)
        self.assertEqual(b'pinned', cached_tool.read_bytes())
        self.assertTrue(list((self.checkout_root / 'tmp').glob('*_prepare/logs/prepare-0.retired')))
        verified_tool = run_make(*tool_arguments)

        self.assertEqual(0, verified_tool.returncode, verified_tool.stderr)
        cached_tool.write_bytes(b'unexpected')

        for (failed_action, make_arguments) in (('tool', tool_arguments), ('prepare', prepare_arguments)):
            with self.subTest(action=failed_action):
                corrupt_tool = run_make(*make_arguments)

                self.assertNotEqual(0, corrupt_tool.returncode)
                self.assertIn('logs/tool.log', corrupt_tool.stderr)
                self.assertNotIn('Traceback', corrupt_tool.stderr)
                self.assertEqual(b'unexpected', cached_tool.read_bytes())
                operation_root = self.checkout_root / 'tmp'
                tool_failures = operation_root.glob(f'*_{failed_action}.failed/logs/tool.log')

                self.assertFalse(list(operation_root.glob(f'*_{failed_action}.in-progress')))
                self.assertTrue(any(('different SHA-256' in failure_log.read_text()) for failure_log in tool_failures))

    def test_debian_acquisition_keeps_the_lock_failure_in_its_operation_log(self) -> None:
        """A rejected snapshot identifies the private cause without printing lock contents."""
        self.base_reference = 'sha256:' + 'c' * 64

        (_, run_make) = self.package_commands()
        wheel_pool = Path(self.enterContext(tempfile.TemporaryDirectory()))
        compose_path = self.checkout_root / 'compose/images.yaml'
        compose_document = work.read_record(compose_path)

        compose_document['x-build-targets']['alias']['x-package']['os-packages'] = {'lock': '../os.lock', 'packages': ['git']}

        work.write_record(compose_path, compose_document)
        work.write_record(self.checkout_root / 'os.lock', {'snapshot': 'private-invalid-snapshot'})
        acquisition = run_make('packages/acquire-debian', f'WHEELHOUSE={wheel_pool}')

        self.assertNotEqual(0, acquisition.returncode)
        self.assertNotIn('private-invalid-snapshot', acquisition.stdout + acquisition.stderr)
        self.assertIn('logs/os-packages.log', acquisition.stderr)
        failed_run = next((self.checkout_root / 'tmp').glob('*_acquire-debian.failed'))

        self.assertIn('private-invalid-snapshot', (failed_run / 'logs/os-packages.log').read_text())

    def test_test_environment_capture_keeps_os_inputs_without_requiring_a_resolver(self) -> None:
        """The test owner materializes images after its shared check capture."""
        pool = self.checkout_root / 'pool'

        pool.mkdir()
        (pool / 'wheelhouse.pyz').write_bytes(b'qualified tool fixture')
        (self.checkout_root / 'builds').mkdir()

        work.write_record(
            self.checkout_root / 'builds/wheelhouse-release.json',
            {
                'name': 'wheelhouse.pyz',
                'sha256': artifacts.digest(pool / 'wheelhouse.pyz'),
            },
        )

        work.write_record(
            self.checkout_root / 'wheelhouse.lock',
            {
                'inputs': {'pyproject.toml': artifacts.digest(self.checkout_root / 'pyproject.toml')},
                'requested-groups': [],
            },
        )

        (self.checkout_root / 'os.lock').write_text('libfixture=1.0\n')

        operation_run = work.allocate_run(
            self.checkout_root,
            'test',
            {'profile': 'alias', 'engine': self.engine_endpoint, 'dependencies': []},
            'result.json',
        )

        base_id = 'sha256:' + 'c' * 64

        self.declare(
            operation_run,
            'alias',
            self.declaration
            | {
                'base': base_id,
                'resolver': 'ghcr.io/astral-sh/uv:fixture@sha256:' + 'b' * 64,
                'os-packages': {'lock': '../os.lock', 'packages': ['libexample']},
            },
        )

        complete_environment.capture_package(
            repository_root=self.checkout_root,
            operation_run=operation_run,
            wheel_pool=pool,
            package_action='check',
            selection_arguments=['--profile', 'alias'],
        )

        package_inputs = work.read_record(operation_run / 'inputs/package.json')

        self.assertEqual(base_id, package_inputs['base-id'])
        self.assertNotIn('resolver-id', package_inputs)
        self.assertEqual(b'libfixture=1.0\n', (operation_run / 'inputs/os-packages.lock').read_bytes())

    def test_standalone_recipe_requires_a_pool_before_recording_worker_inputs(self) -> None:
        """A missing pool must not become a suggested path or authorize a worker."""

        for pool in (Path('-'), self.checkout_root / 'absent'):
            with self.subTest(pool=pool):
                operation_run = work.allocate_run(
                    self.checkout_root,
                    'check',
                    {'profile': 'package', 'engine': self.engine_endpoint, 'dependencies': []},
                    'result.json',
                )

                inputs = operation_run / 'inputs'

                with self.assertRaisesRegex(ValueError, 'WHEELHOUSE'):
                    complete_environment.capture_package(
                        repository_root=self.checkout_root,
                        operation_run=operation_run,
                        wheel_pool=pool,
                        package_action='check',
                        selection_arguments=['--project', 'pyproject.toml', '--base', self.base_reference],
                    )

                self.assertNotIn('wheelhouse', work.read_record(inputs / 'request.json'))
                self.assertFalse((inputs / 'package.json').exists())
                self.assertFalse((inputs / 'base.txt').exists())

    def test_cleanup_rechecks_borrowers_and_wheelhouse_identity_on_older_stages(self) -> None:
        """Prior releases kept tool copies even after publishing their lock."""
        stage = self.stage()
        retained = self.checkout_root / 'tmp' / stage / 'inputs'
        executable = retained / 'wheelhouse.pyz'
        release = retained / 'tool.json'
        pin = work.read_record(release)
        (retained / 'hub').mkdir()
        executable.write_bytes(b'resolver')
        release.write_text('incomplete')
        borrower = work.allocate_run(self.checkout_root, 'test', {'dependencies': [stage]}, 'tests.json')

        work.clean_runs(self.checkout_root)
        self.assertTrue((retained / 'hub').is_dir())
        request = borrower / 'inputs/request.json'
        work.write_record(request, work.read_record(request) | {'dependencies': []})

        with self.assertWarnsRegex(UserWarning, 'cannot read its release record'):
            work.clean_runs(self.checkout_root)

        self.assertFalse((retained / 'hub').exists())
        self.assertEqual(b'resolver', executable.read_bytes())
        work.write_record(release, pin)
        work.clean_runs(self.checkout_root)
        self.assertFalse(executable.exists())
        self.assertEqual(b'new reviewed bytes', (retained / 'wheelhouse.lock').read_bytes())

    def test_expired_lock_cannot_block_or_replace_the_current_stage(self) -> None:
        """Expired inputs leave a receipt for diagnosis, never a selectable stage."""
        expired = self.stage(b'older bytes')
        current = self.stage()
        work.clean_runs(self.checkout_root, now=datetime.now(UTC) + timedelta(days=8))
        expired_directory = self.checkout_root / 'tmp' / expired

        self.assertTrue((expired_directory / 'result.json').is_file())
        self.assertFalse((expired_directory / 'inputs/package.json').exists())
        operation_run = self.capture(operation='lock-apply')

        self.assertEqual(
            [current],
            complete_environment.reviewed_lock_choices(repository_root=self.checkout_root, operation_run=operation_run),
        )

        with self.assertRaisesRegex(ValueError, 'packages/stage'):
            complete_environment.apply_lock(
                repository_root=self.checkout_root, operation_run=operation_run, selected_run=expired
            )

        self.assertEqual(b'previous reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

    def test_pending_stage_is_preferred_over_an_already_applied_equivalent(self) -> None:
        """Repeated identical stages and applied history do not create a real choice."""
        selected_stage = self.stage()
        first_apply = self.capture(operation='lock-apply')

        complete_environment.apply_lock(
            repository_root=self.checkout_root,
            operation_run=first_apply,
            selected_run=selected_stage
        )

        self.stage(b'next reviewed bytes')
        pending_stage = self.stage(b'next reviewed bytes')
        next_apply = self.capture(operation='lock-apply')

        self.assertEqual(
            [pending_stage],
            complete_environment.reviewed_lock_choices(repository_root=self.checkout_root, operation_run=next_apply),
        )

    def test_changed_intent_engine_or_lock_is_excluded_and_refused_by_the_same_rule(self) -> None:
        """No stage can bypass a mismatch through discovery or explicit selection."""
        selected_stage = self.stage()
        original_project = (self.checkout_root / 'pyproject.toml').read_bytes()

        for discrepancy in (
            'project',
            'lock',
            'base',
            'groups',
            'constraints',
            'input-bytes',
            'current-lock',
            'engine',
        ):
            with self.subTest(discrepancy=discrepancy):
                (self.checkout_root / 'pyproject.toml').write_bytes(original_project)
                (self.checkout_root / 'wheelhouse.lock').write_bytes(b'previous reviewed bytes')
                declaration = dict(self.declaration)
                engine = None

                if discrepancy == 'project':
                    (self.checkout_root / 'other.toml').write_bytes(original_project)
                    declaration['project'] = 'other.toml'
                elif discrepancy == 'lock':
                    (self.checkout_root / 'other.lock').write_bytes(b'previous reviewed bytes')
                    declaration['lock'] = 'other.lock'
                elif discrepancy == 'base':
                    declaration['base'] = 'docker.io/library/python:other@sha256:' + 'b' * 64
                elif discrepancy == 'groups':
                    declaration['groups'] = ['other']
                elif discrepancy == 'constraints':
                    (self.checkout_root / 'constraints.lock').write_bytes(b'other constraints')
                    declaration['constraints'] = 'constraints.lock'
                elif discrepancy == 'input-bytes':
                    (self.checkout_root / 'pyproject.toml').write_bytes(original_project + b'\n'
                        b'# changed intent\n')
                elif discrepancy == 'current-lock':
                    (self.checkout_root / 'wheelhouse.lock').write_bytes(b'unreviewed replacement')
                else:
                    engine = 'unix:///other.sock'

                operation_run = self.capture(operation='lock-apply', declaration=declaration, engine=engine)
                current_bytes = (self.checkout_root / declaration['lock']).read_bytes()

                self.assertEqual(
                    [],
                    complete_environment.reviewed_lock_choices(
                        repository_root=self.checkout_root,
                        operation_run=operation_run
                    ),
                )

                with self.assertRaisesRegex(ValueError, 'Cannot apply'):
                    complete_environment.apply_lock(
                        repository_root=self.checkout_root,
                        operation_run=operation_run,
                        selected_run=selected_stage
                    )

                self.assertEqual(current_bytes, (self.checkout_root / declaration['lock']).read_bytes())

    def test_corrupt_or_missing_selected_stage_never_replaces_the_current_lock(self) -> None:
        """A successful receipt cannot authorize changed payload bytes."""
        selected_stage = self.stage()

        (self.checkout_root / 'tmp' / selected_stage / 'inputs/wheelhouse.lock').write_bytes(b'corrupt retained result')

        for (stage_name, message) in ((selected_stage, 'retained lock bytes'), ('missing-stage', 'not a retained stage')):
            with self.subTest(stage_name=stage_name):
                operation_run = self.capture(operation='lock-apply')

                with self.assertRaisesRegex(ValueError, message):
                    complete_environment.apply_lock(
                        repository_root=self.checkout_root,
                        operation_run=operation_run,
                        selected_run=stage_name
                    )

                self.assertEqual(b'previous reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

    def package_commands(self) -> tuple[Path, Callable[..., subprocess.CompletedProcess[str]]]:
        """Run installed package recipes with a local engine that refuses worker launches."""
        hub_environment = issued_hub(self, self.checkout_root)

        work.write_record(
            self.checkout_root / 'compose/images.yaml',
            {
                'x-build-targets': {
                    'alias': {
                        'image': self.base_reference,
                        'x-package': {
                            'project': '../pyproject.toml',
                            'lock': '../wheelhouse.lock',
                            'groups': [],
                            'base': self.base_reference,
                            'resolver': 'ghcr.io/astral-sh/uv:fixture@sha256:' + 'b' * 64,
                        },
                    },
                    'no-python': {'image': self.base_reference, 'build': {}},
                },
                'services': {
                    service_name: {'image': self.base_reference}
                    for service_name in ('alias', 'no-python')
                },
            },
        )

        owner_root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'owner'

        shutil.copytree(hub_environment['HUB_RELEASE_ROOT'], owner_root)
        client_path = owner_root / 'tools/docker_context.sh'
        client_source = client_path.read_text()

        client_path.write_text(
            client_source
            + r'''
docker_client_prepare() {
    docker_client_directory=$PROOF_CLIENT
    mkdir -m 700 -- "$docker_client_directory"
    engine=("$PROOF_PYTHON" -B "$PROOF_ENGINE")
}
docker_client_cleanup() { rmdir -- "$docker_client_directory"; }
'''
        )

        fake_engine = owner_root / 'engine.py'

        fake_engine.write_text('''import json,sys
from pathlib import Path
arguments=sys.argv[1:]
if arguments[0]=='compose':
    print(Path(arguments[arguments.index('-f')+1]).read_text())
elif arguments[:2]==['image','inspect'] and arguments[-1]=='sha256:'+'c'*64:
    print(json.dumps({'id':arguments[-1],'os':'linux','architecture':'amd64'}))
elif arguments[0]=='ps':
    pass
else:
    raise SystemExit('Unexpected execution prerequisite: '+repr(arguments))
''')

        makefile = self.checkout_root / 'Makefile'

        makefile.write_text(
            f'REPOSITORY_ROOT := {self.checkout_root}\n'
            f'include {self.checkout_root}/hub/bootstrap/tools/hub.mk\n'
            f'override provider_tools := {owner_root}/tools\n'
            f'override provider_inputs := export NMR_SELECTED_DOCKER_ENDPOINT=unix:///fixture.sock; source "{owner_root}/tools/operator.sh" "{self.checkout_root}"; '
            f'provider_declaration() {{ echo render >&2; cat compose/images.yaml; }}\n'
        )

        make_program = r'''set -euo pipefail
git() { printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'; }
export -f git
exec make --no-print-directory -C "$@"
'''

        environment = (
            os.environ
            | hub_environment
            | {
                'PROOF_CLIENT': str(owner_root / 'client'),
                'PROOF_PYTHON': sys.executable,
                'PROOF_ENGINE': str(fake_engine),
            }
        )

        def run_make(*make_arguments: str, selected_profile: str = 'alias', fail_receipt: bool = False) -> subprocess.CompletedProcess[str]:
            """Exercise the generated recipes with only the engine and build ports replaced."""

            return subprocess.run(  # ruffer: ignore[ruff-S603] -- Actual recipe with fixed discovery and engine ports.
                [
                    '/bin/bash',
                    '-c',
                    make_program,
                    'package-apply-make',
                    str(self.checkout_root),
                    *(make_arguments or ('packages/apply',)),
                    'PROFILE=' + selected_profile,
                ],
                env=environment | {'PROOF_FAIL_APPLY_RESULT': '1' if fail_receipt else ''},
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )

        return (owner_root, run_make)

    def test_build_asks_for_a_pool_only_for_python_profiles(self) -> None:
        """Only the chosen build target can require a Python wheel pool."""
        (owner_root, run_make) = self.package_commands()

        (owner_root / 'tools/image_build.sh').write_text('printf "%s\\n" "$4"\n')

        for (build_result, expected_pool) in (
            (run_make('build', 'WHEELHOUSE=/pool'), '/pool'),
            (run_make('build', selected_profile='no-python'), '-'),
            (run_make('build', 'WHEELHOUSE=missing', selected_profile='no-python'), '-'),
        ):
            self.assertEqual(0, build_result.returncode, build_result.stderr)
            self.assertEqual(1, build_result.stderr.splitlines().count('render'))
            self.assertEqual(expected_pool, build_result.stdout.strip())

        for (rejected_build, message) in (
            (run_make('build'), 'Supply WHEELHOUSE=<value>'),
            (run_make('build', selected_profile='absent'), 'Invalid PROFILE=absent. Choose from alias no-python.'),
        ):
            self.assertNotEqual(0, rejected_build.returncode)
            self.assertIn(message, rejected_build.stderr)

    def test_real_apply_owner_automatically_selects_one_stage_without_a_pool_or_images(self) -> None:
        """The actual shared CLI requires no package runtime for an exact file apply."""
        (_, run_make) = self.package_commands()
        selected_stage = self.stage()
        applied = run_make()

        self.assertEqual(0, applied.returncode, applied.stderr)
        self.assertIn(selected_stage, applied.stdout)
        self.assertEqual(b'new reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())
        apply_run = next((self.checkout_root / 'tmp').glob('*_lock-apply'))
        result = work.read_record(apply_run / 'result.json')

        self.assertEqual('success', result['outcome'])
        self.assertEqual(selected_stage, result['source_run'])

        repeated = run_make()

        self.assertEqual(0, repeated.returncode, repeated.stderr)
        self.assertIn(selected_stage, repeated.stdout)

        first_pending = self.stage(b'first pending bytes')
        second_pending = self.stage(b'second pending bytes')

        ambiguous = run_make()

        self.assertNotEqual(0, ambiguous.returncode)
        self.assertIn('Available STAGE values', ambiguous.stderr)
        self.assertIn(first_pending, ambiguous.stderr)
        self.assertIn(second_pending, ambiguous.stderr)
        self.assertEqual(b'new reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

        empty_selection = run_make('packages/apply', 'STAGE=')

        self.assertNotEqual(0, empty_selection.returncode)
        self.assertIn('explicit stage name is empty', empty_selection.stderr)
        self.assertEqual(b'new reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

        selected = run_make('packages/apply', 'STAGE=' + first_pending)

        self.assertEqual(0, selected.returncode, selected.stderr)
        self.assertEqual(b'first pending bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

        no_environment = run_make(selected_profile='no-python')

        self.assertNotEqual(0, no_environment.returncode)
        self.assertIn('declares no x-package environment', no_environment.stderr)
        self.assertEqual(b'first pending bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

    def test_receipt_failure_after_replacement_retries_without_rewriting_the_lock(self) -> None:
        """The next invocation observes the published bytes even if result recording failed."""
        (owner_root, run_make) = self.package_commands()
        recovery_stage = self.stage(b'recovered reviewed bytes')
        projection_path = owner_root / 'hub/complete_environment.py'

        projection_path.rename(projection_path.with_name('apply_projection_implementation.py'))

        projection_path.write_text('''import os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hub import apply_projection_implementation as projection
_original_write_record = projection.write_record
def write_record(record_path, facts):
    if os.environ.get('PROOF_FAIL_APPLY_RESULT') and record_path.name == 'result.json' and 'source_run' in facts:
        raise OSError('injected failure after lock replacement')
    return _original_write_record(record_path, facts)
projection.write_record=write_record
sys.modules[__name__]=projection
''')

        failed_receipt = run_make(fail_receipt=True)

        self.assertNotEqual(0, failed_receipt.returncode)
        self.assertIn('injected failure after lock replacement', failed_receipt.stderr)
        self.assertEqual(b'recovered reviewed bytes', (self.checkout_root / 'wheelhouse.lock').read_bytes())

        (failed_run,) = (self.checkout_root / 'tmp').glob('*_lock-apply.failed')
        observed_result = work.read_record(failed_run / 'result.json')

        self.assertEqual(recovery_stage, work.read_record(failed_run / 'inputs/selected-run.json')['requested_run'])
        self.assertEqual('failure', observed_result['outcome'])
        self.assertEqual(observed_result['selected_sha256'], observed_result['observed_sha256'])
        self.assertFalse(list((self.checkout_root / 'tmp').glob('*_lock-apply.in-progress')))
        applied_identity = (self.checkout_root / 'wheelhouse.lock').stat()

        recovered = run_make()

        self.assertEqual(0, recovered.returncode, recovered.stderr)
        final_identity = (self.checkout_root / 'wheelhouse.lock').stat()

        self.assertEqual(
            (applied_identity.st_ino, applied_identity.st_mtime_ns),
            (final_identity.st_ino, final_identity.st_mtime_ns)
        )
