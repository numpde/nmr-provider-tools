"""Complete Python environment capture, resolution, application and installation."""

import argparse
import hashlib
import json
import os
import re
import reprlib
import tempfile
import tomllib
import traceback
from pathlib import Path, PurePosixPath
from typing import Any, NotRequired, TypedDict

from acquisition_tool.adapters import public_release
from acquisition_tool.context import (
    open_regular_file,
    read_regular_file,
    resolve_context_path,
    source_git,
)

from hub import artifacts, debian, image_identity

from hub.work import (
    RetainedRun,
    read_record,
    run_lock,
    run_snapshot,
    write_record,
)


def normalize_package_declaration(
    *,
    repository_root: Path,
    declaration_directory: Path,
    package_declaration: dict[str, Any],
) -> dict[str, Any]:
    """Normalize shared package inputs before capture or image comparison."""
    supported_package_fields = {'project', 'lock', 'base', 'resolver', 'groups', 'constraints', 'os-packages'}

    if not (package_declaration.keys() <= supported_package_fields):
        raise ValueError(f'Cannot select environment: unknown x-package fields {sorted(package_declaration.keys() - supported_package_fields)}')

    project_relative_path = resolve_context_path(
        repository_root,
        str(declaration_directory / package_declaration['project'])
    )

    lock_relative_path = (
        resolve_context_path(repository_root, str(declaration_directory / package_declaration['lock']))
        if package_declaration.get('lock')
        else str(Path(project_relative_path).with_name('wheelhouse.lock'))
    )

    if not (project_relative_path != lock_relative_path):
        raise ValueError('The environment lock must be separate from its project declaration')

    dependency_groups = package_declaration.get('groups', [])

    if not (
        isinstance(dependency_groups, list) and
        all(
            (isinstance(dependency_group, str) and dependency_group)
            for dependency_group in dependency_groups
        )
    ):
        raise ValueError('Declare x-package.groups as a list of dependency-group names')

    environment_inputs = {
        'project': project_relative_path,
        'lock': lock_relative_path,
        'groups': dependency_groups,
        'base': image_identity.immutable_image(package_declaration['base']),
    }

    if package_declaration.get('resolver'):
        environment_inputs['resolver'] = image_identity.immutable_image(package_declaration['resolver'])

    if package_declaration.get('constraints'):
        environment_inputs['constraints'] = resolve_context_path(
            repository_root,
            str(declaration_directory / package_declaration['constraints'])
        )

        if not (environment_inputs['constraints'] != lock_relative_path):
            raise ValueError('The output lock must be separate from issued constraints')

    if 'os-packages' in package_declaration:
        selection = package_declaration['os-packages']

        if not (
            isinstance(selection, dict) and
            (selection.keys() == {'lock', 'packages'}) and
            isinstance(selection['packages'], list) and
            (selection['packages']) and
            all(
                (isinstance(name, str) and re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', name))
                for name in selection['packages']
            )
        ):
            raise ValueError('Declare os-packages with a lock path and a nonempty packages list of Debian package names.')

        os_lock = resolve_context_path(repository_root, str(declaration_directory / selection['lock']))

        if os_lock in (
            project_relative_path,
            lock_relative_path,
            environment_inputs.get('constraints'),
            'compose/images.yaml',
        ):
            raise ValueError(f'Cannot use {os_lock} as both a Debian lock and another dependency input')

        environment_inputs['os-packages'] = os_lock
        environment_inputs['packages'] = sorted(set(selection['packages']))

    return environment_inputs


def _package_selection(
    *,
    repository_root: Path,
    operation_run: Path,
    selection_arguments: list[str],
) -> tuple[str, dict[str, Any] | None]:
    """Read a target's x-package or explicit standalone recipe inputs."""
    argument_parser = argparse.ArgumentParser()
    source_selector = argument_parser.add_mutually_exclusive_group(required=True)

    source_selector.add_argument('--profile')
    source_selector.add_argument('--project')
    argument_parser.add_argument('--lock')
    argument_parser.add_argument('--base')
    argument_parser.add_argument('--resolver')
    argument_parser.add_argument('--group', action='append', default=[])
    argument_parser.add_argument('--constraints')
    argument_parser.add_argument('--debian-snapshot')
    selection_options = argument_parser.parse_args(selection_arguments)

    if selection_options.profile:
        if (
            selection_options.lock or
            selection_options.base or
            selection_options.resolver or
            selection_options.group or
            selection_options.constraints
        ):
            argument_parser.error('A declared profile owns its package inputs; use --project for an independent recipe')

        declared_services = json.loads((operation_run / 'inputs/compose.json').read_text())['x-build-targets']
        selected_service = declared_services[selection_options.profile]

        if 'x-package' not in selected_service:
            if not ('build' in selected_service):
                raise ValueError(f'Cannot select {selection_options.profile}: expected a build target or an x-package environment')

            return (selection_options.profile, None)

        package_declaration = dict(selected_service['x-package'])

        if 'build' not in selected_service:
            (operation_run / 'inputs/environment-only').touch()

        declaration_directory = repository_root / 'compose'
    else:
        if not selection_options.base:
            argument_parser.error(
                'Standalone --project requires --base with the immutable Python image used to resolve and check its environment'
            )

        package_declaration = {
            'project': selection_options.project,
            'base': selection_options.base,
            'groups': selection_options.group,
        }

        package_declaration.update(
            {
                environment_field: getattr(selection_options, environment_field)
                for environment_field in ('lock', 'resolver', 'constraints')
                if getattr(selection_options, environment_field)
            }
        )

        declaration_directory = repository_root

    environment_inputs = normalize_package_declaration(
        repository_root=repository_root,
        declaration_directory=declaration_directory,
        package_declaration=package_declaration,
    )

    if selection_options.debian_snapshot is not None:
        if 'os-packages' not in environment_inputs:
            raise ValueError('Select a profile with os-packages to lock a Debian snapshot.')

        debian.require_snapshot(selection_options.debian_snapshot)
        environment_inputs['snapshot'] = selection_options.debian_snapshot
        environment_inputs['lock'] = environment_inputs['os-packages']

    return (selection_options.profile or environment_inputs['lock'], environment_inputs)


def _capture_dependency_inputs(
    *,
    repository_root: Path,
    captured_inputs: Path,
    environment_inputs: dict[str, Any],
) -> dict[str, str]:
    """Retain editable project inputs and their declared local wheel bytes."""
    project_relative_path = environment_inputs['project']
    intent_paths = [project_relative_path]

    if environment_inputs.get('constraints'):
        intent_paths.append(environment_inputs['constraints'])

    input_hashes = {}

    for relative_path in intent_paths:
        input_hashes[relative_path] = artifacts.copy_input(
            input_path=repository_root / relative_path,
            captured_path=captured_inputs / 'intent' / relative_path
        )

    project_document = tomllib.loads((captured_inputs / 'intent' / project_relative_path).read_text())

    for source_declaration in project_document.get('tool', {}).get('wheelhouse', {}).get('sources', {}).values():
        if isinstance(source_declaration, dict) and ('path' in source_declaration):
            local_wheel_path = Path(source_declaration['path'])

            if local_wheel_path.is_absolute():
                if not (local_wheel_path.parent == Path('/pool')):
                    raise ValueError(f'Cannot capture local wheel {local_wheel_path}: use a project-relative artifact or /pool/<wheel>')

                continue

            relative_path = resolve_context_path(
                repository_root,
                str((repository_root / project_relative_path).parent / local_wheel_path)
            )

            if relative_path not in input_hashes:
                input_hashes[relative_path] = artifacts.copy_input(
                    input_path=repository_root / relative_path,
                    captured_path=captured_inputs / 'intent' / relative_path
                )

    return input_hashes


def _require_committed_dependencies(
    *,
    repository_root: Path,
    captured_inputs: Path,
    environment_inputs: dict[str, Any],
) -> None:
    """Compare Git with the bytes being built, never a later reread of live inputs."""
    source_revision = read_record(captured_inputs / 'request.json')['revision']

    for declaration_field in ('project', 'constraints', 'lock'):
        if declaration_field not in environment_inputs:
            continue

        relative_path = environment_inputs[declaration_field]

        captured_path = (
            captured_inputs / 'previous.lock'
            if relative_path == environment_inputs['lock']
            else captured_inputs / 'intent' / relative_path
        )

        if not (
            source_git(repository_root, 'show', f'{source_revision}:{relative_path}')
            == read_regular_file(captured_path)[0]
        ):
            raise ValueError(f'Cannot build: dependency input {relative_path} differs from the selected commit')


def _capture_package_workers(
    *,
    repository_root: Path,
    operation_run: Path,
    wheel_pool: Path,
    engine_endpoint: str,
    package_action: str,
    environment_inputs: dict[str, Any],
) -> None:
    """Materialize execution inputs only for actions that actually run workers."""
    captured_inputs = operation_run / 'inputs'
    resolve_image = image_identity.image_resolver(operation_run.parent.parent, engine_endpoint)
    selected_base = resolve_image(environment_inputs['base'])

    (captured_inputs / 'base.txt').write_text(selected_base + '\n')
    environment_inputs['base-id'] = selected_base

    if 'snapshot' in environment_inputs:
        return

    if (package_action in ('stage', 'lock')) and ('resolver' in environment_inputs):
        environment_inputs['resolver-id'] = resolve_image(environment_inputs['resolver'])

    # The test owner also captures with check before materializing an image.
    if package_action == 'acquire-debian' and 'os-packages' not in environment_inputs:
        raise ValueError('Select a profile with os-packages to acquire Debian archives.')

    if ('os-packages' in environment_inputs) and (package_action in ('acquire', 'acquire-debian', 'check', 'build')):
        os_lock_relative = environment_inputs['os-packages']

        os_lock_digest = artifacts.copy_input(
            input_path=repository_root / os_lock_relative,
            captured_path=captured_inputs / 'os-packages.lock'
        )

        if package_action == 'build':
            source_revision = read_record(captured_inputs / 'request.json')['revision']

            if (
                hashlib.sha256(source_git(repository_root, 'show', f'{source_revision}:{os_lock_relative}')).hexdigest()
                != os_lock_digest
            ):
                raise ValueError(f'Cannot build: captured OS package intent {os_lock_relative} differs from the selected commit')

        (captured_inputs / 'os-pool.txt').write_text(str(wheel_pool / 'debian') + '\n')

        if package_action == 'acquire-debian':
            (captured_inputs / 'scratch').mkdir(mode=0o700)

            return

    try:
        environment_inputs['tool_sha256'] = _prepare_tool(
            repository_root=repository_root,
            captured_inputs=captured_inputs,
            wheel_pool=wheel_pool,
            package_action=package_action,
        )
    except (OSError, ValueError, KeyError, TypeError) as tool_error:
        (operation_run / 'logs/tool.log').write_text(traceback.format_exc())

        tool_diagnostic = (
            'Cannot prepare Wheelhouse. Inspect logs/tool.log and set damaged bytes aside. '
            'To fill a missing cache entry before an offline run, use make packages/acquire with the same PROFILE and WHEELHOUSE.'
        )

        raise WheelhouseError(tool_diagnostic) from tool_error


class WheelhouseError(ValueError):
    """The operation record holds the private tool failure."""


def _prepare_tool(*, repository_root: Path, captured_inputs: Path, wheel_pool: Path, package_action: str) -> str:
    """Only a missing executable may request a download."""
    tool_release = json.loads(read_regular_file(repository_root / 'builds/wheelhouse-release.json')[0])
    tool_path = public_release.artifact_path(wheel_pool, tool_release['name'])

    write_record(captured_inputs / 'tool.json', tool_release)

    expected_sha256 = tool_release['sha256']
    can_acquire = (package_action in ('tool', 'lock', 'stage', 'prepare', 'acquire'))

    if can_acquire:
        public_release.validate_artifact(artifact_url=tool_release['url'], expected_sha256=expected_sha256)

    try:
        _capture_tool(
            tool_path=tool_path,
            expected_sha256=expected_sha256,
            worker_inputs=None if package_action == 'tool' else captured_inputs,
        )
    except FileNotFoundError as missing_input:
        if not (can_acquire and (missing_input.filename == tool_path.name)):
            raise

        (captured_inputs / 'tool-scratch').mkdir(mode=0o700)
        write_record(captured_inputs / 'tool-missing.json', [tool_path.name])

    return expected_sha256


def _capture_tool(*, tool_path: Path, expected_sha256: str, worker_inputs: Path | None) -> None:
    """Bind the executable used by workers to this operation's pin."""

    with open_regular_file(tool_path) as cached_tool:
        if worker_inputs is None:
            public_release.copy_verified(cached_tool, artifact_name=tool_path.name, expected_sha256=expected_sha256)

            return

        with (worker_inputs / 'wheelhouse.pyz').open('xb') as executable:
            public_release.copy_verified(cached_tool, executable, artifact_name=tool_path.name, expected_sha256=expected_sha256)
            os.fchmod(executable.fileno(), 0o644)


def publish_tool(captured_inputs: Path) -> None:
    """Capture the verified pool winner after the acquisition worker retires."""
    tool_release = read_record(captured_inputs / 'tool.json')
    package_request = read_record(captured_inputs / 'request.json')

    tool_path = public_release.publish_download(
        tool_release,
        artifact_pool=Path(package_request['wheelhouse']),
        worker_scratch=captured_inputs / 'tool-scratch',
    )

    if package_request['operation'] != 'tool':
        _capture_tool(tool_path=tool_path, expected_sha256=tool_release['sha256'], worker_inputs=captured_inputs)


def lock_matches_inputs(
    locked_environment: dict[str, Any],
    *,
    input_hashes: dict[str, str],
    dependency_groups: list[str],
) -> bool:
    """Use the same complete input inventory for capture and retained image selection."""
    return (
        (locked_environment.get('inputs') == input_hashes) and
        (locked_environment.get('requested-groups', []) == dependency_groups)
    )


def capture_package(
    *,
    repository_root: Path,
    operation_run: Path,
    wheel_pool: Path,
    package_action: str,
    selection_arguments: list[str],
) -> None:
    """Capture one declared environment. Only package workers need a wheel pool."""
    captured_inputs = operation_run / 'inputs'

    (profile, environment_inputs) = _package_selection(
        repository_root=repository_root,
        operation_run=operation_run,
        selection_arguments=selection_arguments,
    )

    needs_workers = (environment_inputs is not None) and (package_action != 'apply')

    if needs_workers:
        if not (wheel_pool.is_absolute() and wheel_pool.is_dir()):
            raise ValueError(f'Cannot {package_action} {profile=}: expected an existing absolute WHEELHOUSE directory, received {wheel_pool!s}')

    with run_lock(operation_run.parent.parent):
        request = read_record(captured_inputs / 'request.json')

        if not ((environment_inputs is not None) or (request['operation'] == 'build')):
            raise ValueError(f'Cannot select Python packages: {profile} declares no x-package environment')

        if (environment_inputs is None) or (request['profile'] == 'package'):
            request['profile'] = profile

        if needs_workers:
            request['wheelhouse'] = str(wheel_pool)

        write_record(captured_inputs / 'request.json', request)

    write_record(captured_inputs / 'package.json', environment_inputs)

    if environment_inputs is None:
        (captured_inputs / 'scratch').mkdir(mode=0o700)
        (captured_inputs / 'no-python-environment').touch()

        return

    if needs_workers:
        _capture_package_workers(
            engine_endpoint=request['engine'],
            repository_root=repository_root,
            operation_run=operation_run,
            wheel_pool=wheel_pool,
            package_action=package_action,
            environment_inputs=environment_inputs,
        )

        if package_action in ('tool', 'acquire-debian'):
            return

    _capture_environment_lock(
        repository_root=repository_root,
        captured_inputs=captured_inputs,
        package_action=package_action,
        environment_inputs=environment_inputs,
    )


def _capture_environment_lock(
    *,
    repository_root: Path,
    captured_inputs: Path,
    package_action: str,
    environment_inputs: dict[str, Any],
) -> None:
    """Bind the dependency sources and existing lock to the selected operation."""

    if 'snapshot' in environment_inputs:
        input_hashes = {'compose/images.yaml': artifacts.digest(captured_inputs / 'declaration/compose/images.yaml')}
    else:
        input_hashes = _capture_dependency_inputs(
            repository_root=repository_root,
            captured_inputs=captured_inputs,
            environment_inputs=environment_inputs,
        )

    environment_inputs['input_hashes'] = input_hashes
    environment_inputs['previous_lock_sha256'] = None
    lock_path = repository_root / environment_inputs['lock']

    if lock_path.exists() or lock_path.is_symlink():
        environment_inputs['previous_lock_sha256'] = artifacts.copy_input(
            input_path=lock_path,
            captured_path=captured_inputs / 'previous.lock'
        )

    if package_action in ('build', 'check', 'acquire'):
        if not (environment_inputs['previous_lock_sha256'] is not None):
            raise FileNotFoundError(f'Cannot {package_action}: complete environment lock {lock_path} is missing')

        locked_environment = json.loads((captured_inputs / 'previous.lock').read_text())

        if not lock_matches_inputs(
            locked_environment,
            input_hashes=input_hashes,
            dependency_groups=environment_inputs['groups'],
        ):
            raise ValueError(f'Cannot {package_action}: {lock_path} does not describe the captured project, groups and constraints; resolve it again')

        artifacts.copy_input(
            input_path=captured_inputs / 'previous.lock',
            captured_path=captured_inputs / 'wheelhouse.lock'
        )

    if package_action == 'build':
        _require_committed_dependencies(
            repository_root=repository_root,
            captured_inputs=captured_inputs,
            environment_inputs=environment_inputs,
        )

    write_record(captured_inputs / 'package.json', environment_inputs)
    (captured_inputs / 'scratch').mkdir(mode=0o700)


def package_arguments(operation_run: Path, package_action: str, upgrade_packages: list[str]) -> None:
    """Project fixed Wheelhouse commands; its parser and solver own package meaning."""
    captured_inputs = operation_run / 'inputs'
    environment_inputs = read_record(captured_inputs / 'package.json')
    worker_project_path = '/stage/intent/' + environment_inputs['project']

    if package_action in ('stage', 'lock'):
        wheelhouse_arguments = [
            'lock',
            '--project',
            worker_project_path,
            '--lock',
            '/scratch/wheelhouse.lock',
            '--pool',
            '/pool',
        ]

        for dependency_group in environment_inputs['groups']:
            wheelhouse_arguments += ['--group', dependency_group]

        if environment_inputs.get('constraints'):
            wheelhouse_arguments += ['--constraints', '/stage/intent/' + environment_inputs['constraints']]

        if environment_inputs['previous_lock_sha256']:
            wheelhouse_arguments += ['--seed-lock', '/stage/previous.lock']

        for package_name in upgrade_packages:
            wheelhouse_arguments += ['--upgrade-package', package_name]

        artifacts.write_arguments(captured_inputs / 'command.argv', wheelhouse_arguments)
    elif package_action == 'prepare':
        source_declarations = (
            tomllib
            .loads((captured_inputs / 'intent' / environment_inputs['project']).read_text())
            .get('tool', {})
            .get('wheelhouse', {})
            .get('sources', {})
        )

        exact_packages = [
            package_name
            for (package_name, source_declaration) in source_declarations.items()
            if isinstance(source_declaration, dict) and ('sha256' in source_declaration)
        ]

        artifacts.write_arguments(captured_inputs / 'packages.argv', exact_packages)

        for (package_index, package_name) in enumerate(exact_packages):
            artifacts.write_arguments(
                captured_inputs / f'command-{package_index}.argv',
                ['acquire', '--project', worker_project_path, '--package', package_name, '--pool', '/pool'],
            )
    else:
        artifacts.write_arguments(
            captured_inputs / 'command.argv',
            [package_action, '--lock', '/stage/wheelhouse.lock', '--pool', '/pool']
        )


def _lock_filename(inputs: dict[str, Any]) -> str:
    return 'os-packages.lock' if 'snapshot' in inputs else 'wheelhouse.lock'


def resolved_lock(operation_run: Path) -> None:
    """Bind solver output to captured intent without changing its package selection."""
    environment_inputs = read_record(operation_run / 'inputs/package.json')
    filename = _lock_filename(environment_inputs)
    resolved_environment = json.loads(read_regular_file(operation_run / 'inputs/scratch' / filename)[0])

    if 'snapshot' in environment_inputs:
        debian.validate(
            resolved_environment,
            environment_inputs,
            read_record(operation_run / 'inputs/base-observed')['architecture'],
        )
    else:
        resolved_environment['inputs'] = environment_inputs['input_hashes']

        # Wheelhouse normalizes groups. Retain the exact request for stale-input admission.
        resolved_environment['requested-groups'] = environment_inputs['groups']

    retained_lock_path = operation_run / 'inputs' / filename

    retained_lock_path.write_text(json.dumps(resolved_environment, indent=2, sort_keys=True) + '\n')
    retained_lock_path.chmod(0o644)

    write_record(
        operation_run / 'result.json',
        {
            'lock': 'inputs/' + filename,
            'sha256': artifacts.digest(retained_lock_path),
            'target': environment_inputs['lock'],
        },
    )


def reviewed_lock_problem(
    retained_run: RetainedRun,
    operation_request: dict[str, Any],
    environment_inputs: dict[str, Any],
) -> str | None:
    """Own the same eligibility rule for stage discovery and final application."""
    reviewed_request = retained_run.request_facts
    reviewed_result = retained_run.output_facts

    if not (
        ((reviewed_request['operation'], reviewed_request['engine']) == ('lock', operation_request['engine'])) and
        (reviewed_result is not None) and
        (reviewed_result['outcome'] == 'success')
    ):
        return 'select a successful lock run for the selected engine'

    # Other lock producers can share this operation name without a package declaration.
    if reviewed_request['output'] != 'result.json':
        return 'select a package lock stage'

    if reviewed_result.get('inputs_released') is True:
        return 'the reviewed lock inputs expired. Select a retained stage or run make packages/stage again'

    reviewed_inputs = read_record(retained_run.run_directory / 'inputs/package.json')

    if not (
        all(
            (reviewed_inputs.get(environment_field) == environment_inputs.get(environment_field))
            for environment_field in ('project', 'lock', 'base', 'groups', 'constraints', 'input_hashes', 'snapshot')
        ) and
        (
            environment_inputs['previous_lock_sha256']
            in (reviewed_inputs['previous_lock_sha256'], reviewed_result['sha256'])
        )
    ):
        return 'the declaration, dependency inputs or current lock changed since review'

    return None


def reviewed_lock_choices(*, repository_root: Path, operation_run: Path) -> list[str]:
    """Offer distinct pending locks, or one already-applied equivalent result."""
    captured_inputs = operation_run / 'inputs'
    operation_request = read_record(captured_inputs / 'request.json')
    environment_inputs = read_record(captured_inputs / 'package.json')
    candidates = []

    with run_lock(repository_root) as runs_directory:
        (retained_runs, _protected_runs) = run_snapshot(runs_directory)

        for retained_run in retained_runs.values():
            if reviewed_lock_problem(retained_run, operation_request, environment_inputs) is None:
                candidates.append(
                    (
                        *retained_run.completion_order,
                        retained_run.output_facts['sha256'],
                    )
                )

    candidates.sort(reverse=True)
    pending_stages = {}

    for (_completed_at, run_name, lock_sha256) in candidates:
        if lock_sha256 != environment_inputs['previous_lock_sha256']:
            pending_stages.setdefault(lock_sha256, run_name)

    return list(pending_stages.values()) or ([run_name for (_completed_at, run_name, _sha256) in candidates[:1]])


def apply_lock(*, repository_root: Path, operation_run: Path, selected_run: str | None) -> None:
    """Copy an exact reviewed result under the run lock, then replace one lock atomically."""
    captured_inputs = operation_run / 'inputs'
    operation_request = read_record(captured_inputs / 'request.json')
    environment_inputs = read_record(captured_inputs / 'package.json')

    if selected_run is not None:
        write_record(captured_inputs / 'selected-run.json', {'requested_run': selected_run})

        with run_lock(repository_root) as runs_directory:
            (retained_runs, _protected_runs) = run_snapshot(runs_directory)
            retained_run = retained_runs.get(selected_run)

            if retained_run is None:
                raise ValueError(f'Cannot apply package lock: selected_run={reprlib.repr(selected_run)} is not a retained stage')

            selection_problem = reviewed_lock_problem(retained_run, operation_request, environment_inputs)

            if selection_problem is not None:
                raise ValueError(f'Cannot apply {selected_run}: {selection_problem}')

            reviewed_run = retained_run.run_directory
            reviewed_result = retained_run.output_facts

            if not (
                artifacts.copy_input(
                    input_path=reviewed_run / 'inputs' / _lock_filename(environment_inputs),
                    captured_path=captured_inputs / _lock_filename(environment_inputs),
                )
                == reviewed_result['sha256']
            ):
                raise ValueError(f'Cannot apply {selected_run}: retained lock bytes differ from its completed result')

    lock_path = repository_root / environment_inputs['lock']

    for (relative_path, expected_sha256) in environment_inputs['input_hashes'].items():
        if not (artifacts.digest(repository_root / relative_path) == expected_sha256):
            raise ValueError(f'Cannot apply lock: {relative_path} changed during the operation')

    current_lock_sha256 = artifacts.digest(lock_path) if lock_path.exists() or lock_path.is_symlink() else None

    if not (current_lock_sha256 == environment_inputs['previous_lock_sha256']):
        raise ValueError(f'Cannot replace {lock_path}: the existing lock changed during the operation')

    lock_bytes = read_regular_file(captured_inputs / _lock_filename(environment_inputs))[0]
    selected_sha256 = hashlib.sha256(lock_bytes).hexdigest()

    if current_lock_sha256 != selected_sha256:
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile(dir=lock_path.parent, prefix='.wheelhouse-', delete=False) as lock_stream:
            temporary_lock = Path(lock_stream.name)

            try:
                lock_stream.write(lock_bytes)
                lock_stream.flush()
                os.fsync(lock_stream.fileno())
                os.fchmod(lock_stream.fileno(), 0o644)
                temporary_lock.replace(lock_path)
            finally:
                temporary_lock.unlink(missing_ok=True)

    else:
        # A previous replacement may have completed before its durability or
        # result receipt did. Convergence still establishes the same flushes.
        with open_regular_file(lock_path) as lock_stream:
            os.fsync(lock_stream.fileno())

    parent_descriptor = os.open(lock_path.parent, os.O_RDONLY | os.O_DIRECTORY)

    try:
        os.fsync(parent_descriptor)
    finally:
        os.close(parent_descriptor)

    write_record(
        operation_run / 'result.json',
        {
            'path': environment_inputs['lock'],
            'sha256': selected_sha256,
            'source_run': selected_run,
            'changed': current_lock_sha256 != selected_sha256,
        },
    )


def observe_lock_application(*, repository_root: Path, operation_run: Path) -> None:
    """Record actual filesystem state after the applying process has retired.

    A cancelled client may have completed the atomic replacement. Observing the
    selected and previous hashes preserves that distinction without retrying it.
    The shell keeps the checkout lease until this observation is published.
    """
    captured_inputs = operation_run / 'inputs'
    environment_inputs = read_record(captured_inputs / 'package.json')
    lock_path = repository_root / environment_inputs['lock']
    selected_lock = captured_inputs / _lock_filename(environment_inputs)
    observed_sha256 = artifacts.digest(lock_path) if lock_path.exists() or lock_path.is_symlink() else None
    selected_sha256 = artifacts.digest(selected_lock) if selected_lock.exists() else None
    previous_sha256 = environment_inputs['previous_lock_sha256']
    result_path = operation_run / 'result.json'
    result_facts = read_record(result_path) if result_path.exists() else {}

    write_record(
        result_path,
        result_facts
        | {
            'path': environment_inputs['lock'],
            'observed_sha256': observed_sha256,
            'selected_sha256': selected_sha256,
            'previous_sha256': previous_sha256,
        },
    )

    if not (observed_sha256 in (previous_sha256, selected_sha256)):
        raise ValueError(f'Cannot settle lock application for {lock_path}: its current SHA-256 {observed_sha256} matches neither the previous nor selected bytes')


def wheel_destinations(
    selection_entries: list[dict[str, str]],
    destination_directory: str
) -> dict[str, list[dict[str, str]]]:
    """Preserve exact source identities while projecting a caller's container path."""
    destination_root = PurePosixPath(destination_directory)

    if not (destination_root.is_absolute() and ('..' not in destination_root.parts)):
        raise ValueError('Cannot map wheels: the destination directory must be an absolute container path')

    destination_entries = [
        {
            'source_path': wheel_artifact['source_path'],
            'sha256': wheel_artifact['sha256'],
            'destination': str(destination_root / wheel_artifact['filename']),
        }
        for wheel_artifact in selection_entries
    ]

    return {'artifacts': destination_entries}


class SelectedWheel(TypedDict):
    """The compact wheel identity retained by export and consumed by installation."""

    filename: str
    sha256: str


class CheckedWheel(SelectedWheel):
    """The live selection also identifies the original pool or project source."""

    source_path: str


def export_wheels(*, repository_root: Path, run_directory: Path, wheel_pool: Path) -> list[CheckedWheel]:
    """Retain the verified bytes and return their checked source identities."""
    captured_inputs = run_directory / 'inputs'
    selection_entries = read_record(captured_inputs / 'checked.json')['artifact_entries']
    captured_hashes = read_record(captured_inputs / 'package.json')['input_hashes']

    with run_lock(run_directory.parent.parent):
        build_request = read_record(captured_inputs / 'request.json')

        build_request['wheels'] = [
            {'filename': wheel_artifact['filename'], 'sha256': wheel_artifact['sha256']}
            for wheel_artifact in selection_entries
        ]

        write_record(captured_inputs / 'request.json', build_request)

    wheels_directory = captured_inputs / 'wheels'

    wheels_directory.mkdir()

    for wheel_artifact in selection_entries:
        selected_source = PurePosixPath(wheel_artifact['source_path'])
        wheel_filename = wheel_artifact['filename']

        if not (selected_source.name == wheel_filename):
            raise ValueError(f'Cannot export {selected_source} as {wheel_filename=}: the checked filename must match its source')

        if selected_source == (PurePosixPath('/pool') / wheel_filename):
            source_wheel = wheel_pool / wheel_filename
        else:
            relative_source = selected_source.relative_to('/stage/intent')

            if not (str(relative_source) in captured_hashes):
                raise ValueError(f'Cannot export {selected_source}: it is not a captured project dependency')

            source_wheel = captured_inputs / 'intent' / relative_source

        retained_wheel = wheels_directory / wheel_filename
        retained_sha256 = artifacts.copy_input(input_path=source_wheel, captured_path=retained_wheel)
        checked_sha256 = wheel_artifact['sha256']

        if not (retained_sha256 == checked_sha256):
            raise ValueError(f'Cannot export {wheel_filename=}: {retained_sha256=} must match {checked_sha256=}')

    return selection_entries


class InstallationFile(TypedDict):
    """One context file supplied as generated text or verified artifact bytes."""

    mode: int
    text: NotRequired[str]
    sha256: NotRequired[str]


class InstallationContext(TypedDict):
    """The directory permissions and complete file set consumed by BuildKit."""

    mode: int
    files: dict[str, InstallationFile]


def os_installation_context(os_archives: dict[str, str]) -> InstallationContext:
    """Project the verified OS selection without computing unrelated wheel layers."""

    return {
        'mode': 0o700,
        'files': {
            os_package_name(name): {'sha256': digest, 'mode': 0o644}
            for (name, digest) in os_archives.items()
        },
    }


def installation_plan(
    selected_artifacts: list[SelectedWheel],
    requirements: str,
    os_archives: dict[str, str],
) -> dict[str, InstallationContext]:
    """Describe the exact offline contexts without opening artifact payloads."""

    remaining_artifacts = {
        (Path('/wheels') / artifact['filename']).as_uri(): artifact
        for artifact in selected_artifacts
    }

    if not (len(remaining_artifacts) == len(selected_artifacts)):
        raise ValueError('Cannot prepare installation layers: each selected wheel must have a distinct destination')

    checked_lines = []

    for (line_number, requirement_line) in enumerate(requirements.splitlines(keepends=True), start=1):
        requirement_parts = requirement_line.split()
        selected_artifact = remaining_artifacts.pop(requirement_parts[0], None) if requirement_parts else None

        if not (
            (selected_artifact is not None) and
            (requirement_parts[1:] == ['--hash=sha256:' + selected_artifact['sha256']])
        ):
            raise ValueError(f'Cannot prepare installation layers: {line_number=} must identify one selected wheel with its checked hash')

        checked_lines.append((selected_artifact, requirement_line))

    if remaining_artifacts:
        missing_wheel_count = len(remaining_artifacts)

        raise ValueError(f'Cannot prepare installation layers: {missing_wheel_count=} selected wheels are absent from the complete map')

    return _installation_contexts(checked_lines, os_archives)


def _installation_contexts(
    checked_lines: list[tuple[SelectedWheel, str]],
    os_archives: dict[str, str],
) -> dict[str, InstallationContext]:
    """Keep portable and platform installations independently cacheable."""
    layer_lines: dict[str, list[str]] = {'platform': [], 'portable': []}

    contexts: dict[str, InstallationContext] = {
        layer_name: {'mode': 0o700, 'files': {}}
        for layer_name in layer_lines
    }

    for (wheel, requirement_line) in checked_lines:
        wheel_filename = wheel['filename']
        layer_name = 'portable' if wheel_filename.endswith('-none-any.whl') else 'platform'

        layer_lines[layer_name].append(requirement_line)
        contexts[layer_name]['files'][wheel_filename] = {'sha256': wheel['sha256'], 'mode': 0o644}

    for (layer_name, requirement_lines) in layer_lines.items():
        contexts[layer_name]['files']['install.txt'] = {'text': ''.join(requirement_lines), 'mode': 0o600}

    contexts['os_packages'] = os_installation_context(os_archives)

    return contexts


def install_wheels(*, repository_root: Path, run_directory: Path, wheel_pool: Path) -> None:
    """Use one verified selection for both the live layers and the retained build record."""
    wheels = export_wheels(repository_root=repository_root, run_directory=run_directory, wheel_pool=wheel_pool)
    scratch_directory = run_directory / 'inputs/scratch'
    checked_lines: list[tuple[SelectedWheel, str]] = []

    with open_regular_file(scratch_directory / 'selected.txt') as checked_requirements:
        for (requirement_number, wheel) in enumerate(wheels, start=1):
            source_uri = Path(wheel['source_path']).as_uri()
            expected_line = f"{source_uri} --hash=sha256:{wheel['sha256']}\n".encode()
            requirement_line = checked_requirements.read(len(expected_line))

            if not (requirement_line == expected_line):
                raise ValueError(f'Cannot relocate Wheelhouse requirements: line {requirement_number} must identify {source_uri} with its checked hash')

            destination_uri = (Path('/wheels') / wheel['filename']).as_uri()

            checked_lines.append((wheel, destination_uri + requirement_line[len(source_uri):].decode()))

        if not (checked_requirements.read(1) == b''):
            raise ValueError(f'Cannot relocate Wheelhouse requirements: extra entries after {len(wheels)} checked wheels')

    with (scratch_directory / 'install.txt').open('xb') as installation_file:
        installation_file.writelines(line.encode() for (_, line) in checked_lines)

    captured_inputs = run_directory / 'inputs'
    plan = _installation_contexts(checked_lines, {})

    for layer_name in ('platform', 'portable'):
        layer_directory = captured_inputs / 'installation' / layer_name

        layer_directory.mkdir(parents=True)
        layer_directory.chmod(plan[layer_name]['mode'])

        for (filename, entry) in plan[layer_name]['files'].items():
            destination = layer_directory / filename

            if 'text' in entry:
                destination.write_text(entry['text'])
            else:
                # Both paths belong to this captured run, separate from the pool.
                os.link(captured_inputs / 'wheels' / filename, destination)

            destination.chmod(entry['mode'])


def os_package_name(package_name: str) -> str:
    """Admit a persisted APT archive name before using it below a cache root."""

    if not ((Path(package_name).name == package_name) and package_name.endswith('.deb')):
        raise ValueError(f'Cannot retain OS package: {package_name!r} is not a .deb filename')

    return package_name
