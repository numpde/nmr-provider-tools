"""Complete Python environment capture, resolution, application and installation."""

import argparse
import hashlib
import json
import os
import re
import reprlib
import shlex
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any, NotRequired, TypedDict

from acquisition_tool.context import (
    open_regular_file,
    read_regular_file,
    resolve_context_path,
    source_git,
)

from hub import artifacts, image_identity

from hub.work import (
    RetainedRun,
    directory_lease,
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

    if package_declaration.get('os-packages'):
        environment_inputs['os-packages'] = resolve_context_path(
            repository_root,
            str(declaration_directory / package_declaration['os-packages'])
        )

    return environment_inputs


def package_selection(*, repository_root: Path, operation_run: Path, selection_arguments: list[str]) -> None:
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
    argument_parser.add_argument('--os-packages')
    selection_options = argument_parser.parse_args(selection_arguments)

    if selection_options.profile:
        if (
            selection_options.lock or
            selection_options.base or
            selection_options.resolver or
            selection_options.group or
            selection_options.constraints or
            selection_options.os_packages
        ):
            argument_parser.error('A declared profile owns its package inputs; use --project for an independent recipe')

        declared_services = json.loads((operation_run / 'inputs/compose.json').read_text())['x-build-targets']
        selected_service = declared_services[selection_options.profile]

        if 'x-package' not in selected_service:
            # A Node or other non-Python recipe still uses the common build
            # transaction, but it has no Python environment to resolve/install.
            with run_lock(operation_run.parent.parent):
                operation_request = read_record(operation_run / 'inputs/request.json')

                if not ((operation_request['operation'] == 'build') and ('build' in selected_service)):
                    raise ValueError(f'Cannot select Python packages: {selection_options.profile} declares no x-package environment')

                operation_request['profile'] = selection_options.profile

                write_record(operation_run / 'inputs/request.json', operation_request)

            write_record(operation_run / 'inputs/package.json', None)
            (operation_run / 'inputs/no-python-environment').touch()

            return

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

        if selection_options.os_packages:
            package_declaration['os-packages'] = selection_options.os_packages

        declaration_directory = repository_root

    environment_inputs = normalize_package_declaration(
        repository_root=repository_root,
        declaration_directory=declaration_directory,
        package_declaration=package_declaration,
    )

    write_record(operation_run / 'inputs/package.json', environment_inputs)

    with run_lock(operation_run.parent.parent):
        operation_request = read_record(operation_run / 'inputs/request.json')

        if operation_request['profile'] == 'package':
            operation_request['profile'] = selection_options.profile or environment_inputs['lock']

        write_record(operation_run / 'inputs/request.json', operation_request)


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
    package_action: str,
    environment_inputs: dict[str, Any],
) -> None:
    """Materialize execution inputs only for actions that actually run workers."""
    captured_inputs = operation_run / 'inputs'

    with run_lock(operation_run.parent.parent):
        operation_request = read_record(captured_inputs / 'request.json')
        operation_request['wheelhouse'] = str(wheel_pool)

        write_record(captured_inputs / 'request.json', operation_request)

    owning_root = operation_run.parent.parent
    engine_endpoint = read_record(captured_inputs / 'request.json')['engine']
    selected_base = image_identity.acquired_image(owning_root, engine_endpoint, environment_inputs['base'])

    (captured_inputs / 'base.txt').write_text(selected_base + '\n')
    environment_inputs['base-id'] = selected_base

    if (package_action in ('stage', 'lock')) and ('resolver' in environment_inputs):
        environment_inputs['resolver-id'] = image_identity.acquired_image(
            owning_root,
            engine_endpoint,
            environment_inputs['resolver']
        )

    # The test owner also captures with check before materializing an image.
    if 'os-packages' in environment_inputs:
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

        os_selection_digest = hashlib.sha256((environment_inputs['base'] + '\n' + os_lock_digest).encode()).hexdigest()

        (captured_inputs / 'os-pool.txt').write_text(str(wheel_pool / 'debian' / os_selection_digest) + '\n')
        os_packages = (captured_inputs / 'os-packages.lock').read_text().splitlines()

        if not all(
            re.fullmatch(r'[a-z0-9][a-z0-9+.-]*=[^\s]+', package_specification)
            for package_specification in os_packages
        ):
            raise ValueError('Cannot acquire OS packages: each line must pin package=version')

        artifacts.write_arguments(captured_inputs / 'os-packages.argv', os_packages)

    tool_release = json.loads(read_regular_file(repository_root / 'builds/wheelhouse-release.json')[0])
    tool_filename = tool_release['name']

    if not (Path(tool_filename).name == tool_filename):
        raise ValueError('Wheelhouse release name must be a filename in the selected pool')

    write_record(captured_inputs / 'tool.json', tool_release)

    # Bootstrap must work before source-built dependencies or the tool exist.
    if package_action == 'tool':
        return

    tool_sha256 = artifacts.copy_input(
        input_path=wheel_pool / tool_filename,
        captured_path=captured_inputs / 'wheelhouse.pyz'
    )

    if not (tool_sha256 == tool_release['sha256']):
        raise ValueError(f'Cannot use Wheelhouse {tool_filename}: captured bytes differ from its release SHA-256')

    environment_inputs['tool_sha256'] = tool_sha256


def capture_package(*, repository_root: Path, operation_run: Path, wheel_pool: Path, package_action: str) -> None:
    """Capture dependency intent; applying a reviewed lock needs no package workers."""
    captured_inputs = operation_run / 'inputs'
    environment_inputs = read_record(captured_inputs / 'package.json')

    if environment_inputs is None:
        (captured_inputs / 'scratch').mkdir(mode=0o700)

        return

    if package_action != 'apply':
        _capture_package_workers(
            repository_root=repository_root,
            operation_run=operation_run,
            wheel_pool=wheel_pool,
            package_action=package_action,
            environment_inputs=environment_inputs,
        )

        if package_action == 'tool':
            return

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

        if not (
            (locked_environment.get('inputs') == input_hashes) and
            (locked_environment.get('requested-groups', []) == environment_inputs['groups'])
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


def resolved_lock(operation_run: Path) -> None:
    """Bind solver output to captured intent without changing its package selection."""
    environment_inputs = read_record(operation_run / 'inputs/package.json')
    resolved_environment = json.loads(read_regular_file(operation_run / 'inputs/scratch/wheelhouse.lock')[0])
    resolved_environment['inputs'] = environment_inputs['input_hashes']

    # Wheelhouse owns normalized group semantics; retain the caller's exact
    # selection separately for stale-input admission, without a second parser.
    resolved_environment['requested-groups'] = environment_inputs['groups']

    retained_lock_path = operation_run / 'inputs/wheelhouse.lock'

    retained_lock_path.write_text(json.dumps(resolved_environment, indent=2, sort_keys=True) + '\n')
    retained_lock_path.chmod(0o644)

    write_record(
        operation_run / 'result.json',
        {
            'lock': 'inputs/wheelhouse.lock',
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

    if reviewed_result.get('inputs_released') is True:
        return 'the reviewed lock inputs expired. Select a retained stage or run make packages/stage again'

    reviewed_inputs = read_record(retained_run.run_directory / 'inputs/package.json')

    if not (
        all(
            (reviewed_inputs.get(environment_field) == environment_inputs.get(environment_field))
            for environment_field in ('project', 'lock', 'base', 'groups', 'constraints', 'input_hashes')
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
                    input_path=reviewed_run / 'inputs/wheelhouse.lock',
                    captured_path=captured_inputs / 'wheelhouse.lock',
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

    lock_bytes = read_regular_file(captured_inputs / 'wheelhouse.lock')[0]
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
    selected_lock = captured_inputs / 'wheelhouse.lock'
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


def export_wheels(*, repository_root: Path, run_directory: Path, wheel_pool: Path) -> None:
    """Retain the verified selection and its exact relocatable installation map."""
    captured_inputs = run_directory / 'inputs'
    selection_entries = json.loads((captured_inputs / 'checked.json').read_text())['artifact_entries']
    captured_hashes = read_record(captured_inputs / 'package.json')['input_hashes']
    wheel_destinations_map = wheel_destinations(selection_entries, '/wheels')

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

        if selected_source == (PurePosixPath('/pool') / wheel_artifact['filename']):
            source_wheel = wheel_pool / wheel_artifact['filename']
        else:
            relative_source = selected_source.relative_to('/stage/intent')

            if not (str(relative_source) in captured_hashes):
                raise ValueError(f'Cannot export {selected_source}: it is not a captured project dependency')

            source_wheel = captured_inputs / 'intent' / relative_source

        retained_wheel = wheels_directory / wheel_artifact['filename']

        if not (
            artifacts.copy_input(input_path=source_wheel, captured_path=retained_wheel) == wheel_artifact['sha256']
        ):
            raise ValueError('Cannot export selected wheel: retained bytes differ from the verified SHA-256')

    (captured_inputs / 'destinations.json').write_text(json.dumps(wheel_destinations_map))


class SelectedWheel(TypedDict):
    """The compact wheel identity retained by export and consumed by installation."""

    filename: str
    sha256: str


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

    layer_entries = {'platform': [], 'portable': []}

    for (line_number, requirement_line) in enumerate(requirements.splitlines(keepends=True), start=1):
        requirement_parts = requirement_line.split()
        selected_artifact = remaining_artifacts.pop(requirement_parts[0], None) if requirement_parts else None

        if not (
            (selected_artifact is not None) and
            (requirement_parts[1:] == ['--hash=sha256:' + selected_artifact['sha256']])
        ):
            raise ValueError(f'Cannot prepare installation layers: {line_number=} must identify one selected wheel with its checked hash')

        layer_name = 'portable' if selected_artifact['filename'].endswith('-none-any.whl') else 'platform'

        layer_entries[layer_name].append((selected_artifact, requirement_line))

    if remaining_artifacts:
        missing_wheel_count = len(remaining_artifacts)

        raise ValueError(f'Cannot prepare installation layers: {missing_wheel_count=} selected wheels are absent from the complete map')

    contexts: dict[str, InstallationContext] = {}

    for (layer_name, selected_lines) in layer_entries.items():
        contexts[layer_name] = {
            'mode': 0o700,
            'files': {
                'install.txt': {'text': ''.join(
                    line
                    for (_artifact, line) in selected_lines
                ), 'mode': 0o600},
                **{
                    artifact['filename']: {'sha256': artifact['sha256'], 'mode': 0o644}
                    for (artifact, _line) in selected_lines
                },
            },
        }

    contexts['os_packages'] = os_installation_context(os_archives)

    return contexts


def installation_layers(operation_run: Path) -> None:
    """Write the same installation projection that image selection replays."""
    captured_inputs = operation_run / 'inputs'
    selected_artifacts = read_record(captured_inputs / 'request.json')['wheels']
    plan = installation_plan(selected_artifacts, (captured_inputs / 'scratch/install.txt').read_text(), {})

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


def acquire_os_packages(*, os_pool: Path, download_directory: Path, package_specifications: list[str]) -> None:
    """Reuse verified cache bytes for exactly this worker's native APT plan."""

    with tempfile.TemporaryDirectory(prefix='os-acquire-') as apt_directory:
        lists_directory = Path(apt_directory) / 'lists'
        plan_archives = Path(apt_directory) / 'plan-archives'
        installed_status = Path(apt_directory) / 'status'

        (lists_directory / 'partial').mkdir(parents=True)
        (plan_archives / 'partial').mkdir(parents=True)

        # The dpkg frontend lock follows its status file. Preserve the base's
        # installed facts while keeping that lock in caller-owned scratch.
        artifacts.copy_input(input_path=Path('/var/lib/dpkg/status'), captured_path=installed_status)

        apt_environment = os.environ | {'LC_ALL': 'C'}

        apt_arguments = [
            '/usr/bin/apt-get',
            '-o',
            'Acquire::Retries=3',
            '-o',
            'Acquire::ForceHash=SHA256',
            '-o',
            'APT::Sandbox::User=root',
            '-o',
            f'Dir::State::lists={lists_directory}',
            '-o',
            f'Dir::State::status={installed_status}',
            '-o',
            f'Acquire::http::Proxy={os.environ["http_proxy"]}',
            '-o',
            f'Acquire::https::Proxy={os.environ["https_proxy"]}',
        ]

        subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed APT program and captured package pins.
            [*apt_arguments, 'update'],
            env=apt_environment,
            check=True,
        )

        installation_arguments = [
            '--download-only',
            '--reinstall',
            '--no-install-recommends',
            '--yes',
            'install',
            *package_specifications,
        ]

        plan_output = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed APT program and captured package pins.
            [
                *apt_arguments,
                '-o',
                f'Dir::Cache::archives={plan_archives}',
                '--quiet=2',
                '--print-uris',
                *installation_arguments,
            ],
            env=apt_environment,
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout

        selected_archives = {}

        for (archive_line_number, archive_line) in enumerate(plan_output.splitlines(), start=1):
            if not archive_line.strip():
                continue

            try:
                (_, package_name, size_text, archive_hash) = shlex.split(archive_line)
            except ValueError as malformed_plan:
                raise ValueError(
                    f'Cannot acquire OS packages: APT returned an invalid archive plan at line {archive_line_number}'
                ) from malformed_plan

            package_name = os_package_name(package_name)

            if not (
                size_text.isdecimal() and (int(size_text) > 0) and re.fullmatch(r'SHA256:[0-9a-f]{64}', archive_hash)
            ):
                raise ValueError(f'Cannot acquire OS package {package_name!r}: APT did not supply a positive size and SHA256')

            if not (package_name not in selected_archives):
                raise ValueError(f'Cannot acquire OS package {package_name!r}: APT selected its archive more than once')

            selected_archives[package_name] = archive_hash.removeprefix('SHA256:')

        if not ((not package_specifications) or selected_archives):
            raise ValueError('Cannot acquire OS packages: APT returned no archives for the requested pinned packages')

        selection_path = os_pool / 'selection.json'
        cached_selection = read_record(selection_path) if selection_path.exists() else {}

        cached_names = {
            expected_digest: os_package_name(package_name)
            for (package_name, expected_digest) in cached_selection.items()
        }

        for (package_name, expected_digest) in selected_archives.items():
            cached_name = cached_names.get(expected_digest, expected_digest + '.deb')

            try:
                observed_digest = artifacts.copy_input(
                    input_path=os_pool / cached_name,
                    captured_path=download_directory / package_name
                )
            except FileNotFoundError:
                continue

            if observed_digest != expected_digest:
                (download_directory / package_name).unlink()

                sys.stderr.write(f'Cached OS package {package_name!r} has changed; APT will acquire verified bytes.\n')

        subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed APT program and captured package pins.
            [*apt_arguments, '-o', f'Dir::Cache::archives={download_directory}', *installation_arguments],
            env=apt_environment,
            check=True,
        )

        write_record(download_directory / 'selection.json', selected_archives)


def retain_os_packages(operation_run: Path, *, acquisition_directory: Path | None = None) -> None:
    """Capture one admitted selection; accumulated cache contents are not intent."""
    captured_inputs = operation_run / 'inputs'
    os_context = captured_inputs / 'os_packages'

    os_context.mkdir(exist_ok=True)

    if not (captured_inputs / 'os-pool.txt').exists():
        os_context.chmod(os_installation_context({})['mode'])
        write_record(captured_inputs / 'os-archives.json', {})

        return

    os_pool = Path((captured_inputs / 'os-pool.txt').read_text().strip())

    package_source = os_pool if acquisition_directory is None else acquisition_directory
    package_digests = read_record(package_source / 'selection.json')
    published_archives = {}
    os_plan = os_installation_context(package_digests)

    os_context.chmod(os_plan['mode'])

    for (package_name, entry) in os_plan['files'].items():
        expected_digest = entry['sha256']

        observed_digest = artifacts.copy_input(
            input_path=package_source / package_name,
            captured_path=os_context / package_name
        )

        if not (observed_digest == expected_digest):
            raise ValueError(f'Cannot retain OS package {package_name!r}: archive bytes differ from the selected SHA256')

        (os_context / package_name).chmod(entry['mode'])

        if acquisition_directory is not None:
            with tempfile.TemporaryDirectory(prefix='.os-publish-', dir=os_pool) as cache_staging_directory:
                staged_archive = Path(cache_staging_directory) / package_name

                retained_digest = artifacts.copy_input(
                    input_path=os_context / package_name,
                    captured_path=staged_archive
                )

                if not (retained_digest == expected_digest):
                    raise ValueError(f'Cannot publish OS package {package_name!r}: captured bytes changed during publication')

                cached_name = expected_digest + '.deb'

                staged_archive.replace(os_pool / cached_name)

            published_archives[cached_name] = expected_digest

    write_record(captured_inputs / 'os-archives.json', package_digests)

    if acquisition_directory is not None:
        with directory_lease(os_pool, exclusive=True, blocking=True):
            write_record(os_pool / 'selection.json', published_archives)
