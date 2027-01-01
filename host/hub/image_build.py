"""Project declared environments and captured sources for image operations.

Compose and Bake parse their own declarations; shared complete-environment
operations capture and resolve package inputs. This module binds those results
to the exact inputs of image, deployment and test runs.
"""

import hashlib
import json
import os
import re
import reprlib
import shlex
import sys
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any

# Direct isolated scripts and package imports use the same dependency root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub import artifacts, complete_environment, debian, image_identity

# Provider preparation recipes use this import surface across SDK updates.
from hub.artifacts import copy_input as copy_input, digest as digest

from hub.complete_environment import export_wheels as export_wheels, wheel_destinations as wheel_destinations

from hub.work import (
    RetainedRun,
    latest_success,
    read_image_id,
    read_record,
    read_record_bytes,
    run_lock,
    run_snapshot,
    selected_output,
    unretired_image_facts,
    write_record,
)

from acquisition_tool.adapters import public_release

from acquisition_tool.context import (
    materialize_git,
    materialize_gitlink,
    materialize_checkout,
    open_regular_file,
    read_regular_file,
    resolve_context_path,
    source_git,
)

from acquisition_tool.source_update import capture_source, read_pin, verify


def capture_hub(*, repository_root: Path, operation_run: Path) -> None:
    """Record the verified release and capture the files needed by workers."""
    pin_path = repository_root / 'hub/release.json'
    selected_release_pin = read_pin(pin_path)
    executing_release_pin = json.loads(os.environ['HUB_RELEASE_PIN'])

    if selected_release_pin != executing_release_pin:
        raise ValueError(f'Cannot capture shared tools for {repository_root}: its pin differs from the running command; rerun through make.')

    captured_inputs = (operation_run / 'inputs').absolute()
    captured_hub_directory = captured_inputs / 'hub'

    if not ((captured_inputs.resolve(strict=True) == captured_inputs) and (not captured_hub_directory.is_symlink())):
        invalid_inputs = f'Cannot record shared tools at {captured_hub_directory}: use a canonical path without symlinks.'

        raise ValueError(invalid_inputs)

    request_path = captured_inputs / 'request.json'
    run_request = read_record(request_path)

    release_root = Path(os.environ['HUB_RELEASE_ROOT'])
    manifest_sha256 = selected_release_pin['manifest_sha256']

    match run_request:
        case {'hub': recorded_pin} if recorded_pin != selected_release_pin:
            pin_conflict = f'Cannot reuse shared tools. The release pin in {request_path} must match {pin_path}.'

            raise ValueError(pin_conflict)
        # These operations run the leased host tools without granting their files to Docker.
        case (
            {'operation': 'retire', 'profile': 'images', 'output': 'retirement.json'} |
            {'operation': 'cache-gc', 'profile': 'engine', 'output': 'result.json'}
        ):
            if captured_hub_directory.exists():
                unexpected_copy = f'Cannot verify host tools for engine maintenance. Unexpected entry at {captured_hub_directory}.'

                raise ValueError(unexpected_copy)

            verify(release_root, expected_manifest_sha256=manifest_sha256)
        case {'hub': _} if captured_hub_directory.is_dir():
            return
        case _:
            capture_source(source_dir=release_root, destination=captured_hub_directory, expected_manifest_sha256=manifest_sha256)

    run_request['hub'] = selected_release_pin

    write_record(request_path, run_request)


def created_digest_aliases(captured_inputs: Path, manifest_digest: str, output_tags: list[str]) -> list[str]:
    """Attribute only new native digest aliases of this declared build output."""
    previous_aliases = set()

    for inventory_line in (captured_inputs / 'image-digests.before.jsonl').read_text().splitlines():
        inventory_entry = json.loads(inventory_line)
        inventory_repository = inventory_entry['Repository']
        image_digest = inventory_entry['Digest']

        if not (isinstance(inventory_repository, str) and inventory_repository):
            raise ValueError('Cannot record build digest aliases: the previous inventory repository must be a nonempty string')

        if image_digest != '<none>':
            previous_aliases.add(inventory_repository + '@' + image_identity.image_id(image_digest))

    observed_aliases = read_record(captured_inputs / 'image-digests.observed.json')

    if not (
        (observed_aliases is None) or
        (
            isinstance(observed_aliases, list) and
            all(
                isinstance(digest_alias, str)
                for digest_alias in observed_aliases
            )
        )
    ):
        raise ValueError('Cannot record build digest aliases: the resulting image must report a list of digest names or null')

    output_repositories = {
        (output_tag.rsplit(':', 1)[0] if ':' in output_tag.rsplit('/', 1)[-1] else output_tag)
        for output_tag in output_tags
    }

    return sorted(
        set(observed_aliases or [])
        & {
            (output_repository + '@' + manifest_digest)
            for output_repository in output_repositories
        } - previous_aliases
    )


def _copy_output_members(
    *,
    selected_run: Path,
    operation_run: Path,
    source_subdirectory: str,
    destination_subdirectory: str,
    member_names: list[str],
) -> None:
    """Retain admitted regular output members and their source identity."""

    for relative_path in map(PurePosixPath, (source_subdirectory, destination_subdirectory, *member_names)):
        if not (not relative_path.is_absolute() and ('..' not in relative_path.parts)):
            invalid_path = f'Cannot snapshot {relative_path}. Select paths relative to the retained run and consumer inputs.'

            raise ValueError(invalid_path)

    source_directory = selected_run / source_subdirectory
    capture_directory = operation_run / 'inputs' / destination_subdirectory

    if member_names == ['--all-files']:
        member_names = sorted(output_member.name for output_member in source_directory.iterdir())

    if not member_names:
        empty_selection = f'Cannot snapshot {source_directory}. The selection contains no files. Specify file names or select a run with retained output.'

        raise ValueError(empty_selection)

    copied_members = {
        member_name: artifacts.copy_input(input_path=source_directory / member_name, captured_path=capture_directory / member_name)
        for member_name in member_names
    }

    write_record(
        operation_run / 'inputs' / (destination_subdirectory + '.source.json'),
        {'source_run': selected_run.name, 'members': copied_members},
    )


def snapshot_output(
    *,
    repository_root: Path,
    operation_run: Path,
    source_operation: str,
    source_profile: str,
    engine_endpoint: str,
    source_subdirectory: str,
    destination_subdirectory: str,
    member_names: list[str],
) -> None:
    """Copy exactly the selected output's members under the retention lock.

    Copied bytes have provenance, not a permanent dependency on their producer.
    Opening each source through the existing reader refuses linked ancestors.
    """

    with selected_output(repository_root, source_operation, engine_endpoint, source_profile) as (record_path, _facts):
        _copy_output_members(
            selected_run=record_path.parent,
            operation_run=operation_run,
            source_subdirectory=source_subdirectory,
            destination_subdirectory=destination_subdirectory,
            member_names=member_names,
        )


def snapshot_named_output(
    *,
    repository_root: Path,
    operation_run: Path,
    selected_name: str,
    source_operation: str,
    source_profile: str,
    engine_endpoint: str,
    retirement_receipt: str,
    source_subdirectory: str,
    destination_subdirectory: str,
    member_names: list[str],
) -> None:
    """Resume only the explicitly selected source after its original owner retired."""

    with run_lock(repository_root) as retained_parent:
        (retained_entries, _protected) = run_snapshot(retained_parent)

        try:
            (source_directory, source_request, source_facts, _completed) = retained_entries[selected_name]
        except KeyError as missing_run:
            unknown_run = f'Cannot resume {selected_name!r}. Select a retained run in {retained_parent}.'

            raise ValueError(unknown_run) from missing_run

        if (source_request['operation'], source_request['profile'], source_request['engine']) != (
            source_operation,
            source_profile,
            engine_endpoint,
        ):
            raise ValueError(f'Cannot resume {selected_name}: its operation, profile or engine differs from the requested source')

        if source_facts is None:
            receipt_path = PurePosixPath(retirement_receipt)

            if not (
                (retirement_receipt != '-') and not receipt_path.is_absolute() and ('..' not in receipt_path.parts)
            ):
                raise ValueError(f'Cannot resume {selected_name}: supply the original owner retirement receipt')

            retirement_marker = b'retired\n'

            with open_regular_file(source_directory / receipt_path) as receipt:
                if not (receipt.read(len(retirement_marker) + 1) == retirement_marker):
                    raise ValueError(f'Cannot resume {selected_name}: its original owner has not confirmed retirement')

        _copy_output_members(
            selected_run=source_directory,
            operation_run=operation_run,
            source_subdirectory=source_subdirectory,
            destination_subdirectory=destination_subdirectory,
            member_names=member_names,
        )


def _capture_gitlinks(
    *,
    repository_root: Path,
    source_directory: Path,
    inventory: list[dict[str, str]],
    context_paths: set[str],
) -> list[dict[str, str]]:
    """Replace admitted parent Gitlink placeholders with their pinned source trees."""
    submodule_files = []

    for entry in inventory:
        relative_path = entry['path']

        if (entry['mode'] != '160000') or (relative_path not in context_paths):
            continue

        captured_submodule = source_directory / relative_path

        try:
            captured_submodule.rmdir()  # Only the empty placeholder belongs to this capture.
            submodule_inventory = materialize_gitlink(
                repository_root=repository_root / relative_path,
                source_revision=entry['revision'],
                capture_directory=captured_submodule,
            )
        except OSError as failure:
            failure.add_note(f'Cannot capture pinned Gitlink {relative_path!r}. Check the checkout and retry in a fresh run.')
            raise

        submodule_files.extend(
            dict(source_entry, path=relative_path + '/' + source_entry['path'])
            for source_entry in submodule_inventory
        )

    return submodule_files


def _root_context_sources(repository_root: Path, *, source_revision: str, ignore_path: str) -> list[str]:
    """Capture literal inclusions and bound globs by their tree. BuildKit owns matching."""
    rules = source_git(repository_root, 'show', f'{source_revision}:{ignore_path}').split(b'\n')
    patterns = [line.strip() for line in rules if line.strip() and not line.startswith(b'#')]

    if not (patterns and (patterns[0] in (b'*', b'**'))):
        return ['.']

    paths = set()

    for pattern in patterns[1:]:
        # Exclusions can only shrink the input. Any possible re-inclusion
        # must be anchored to a literal name without escapes or traversal.
        if b'!' not in pattern:
            continue

        inclusion = re.fullmatch(rb'!([A-Za-z0-9_.-]+)(?:/[A-Za-z0-9_./*=+-]*)?', pattern)

        if (inclusion is None) or (b'..' in pattern.split(b'/')) or (inclusion[1] in (b'.', b'..')):
            return ['.']

        path = inclusion[1] if b'*' in pattern else pattern[1:]

        paths.add(str(PurePosixPath(path.decode('ascii'))))

    if not paths:
        return []

    # Git resolves optional paths in the pinned revision with literal pathspecs.
    listing = source_git(repository_root, 'ls-tree', '-z', source_revision, '--', *sorted(paths))

    return [entry.split(b'\t', 1)[1].decode('utf-8') for entry in listing.split(b'\0') if entry]


def _recipe_sources(repository_root: Path, *, source_revision: str, context: str, dockerfile: str) -> list[str]:
    """Prefer the recipe-specific ignore file over the root file."""
    ignore_path = dockerfile + '.dockerignore'

    if not source_git(repository_root, 'ls-tree', source_revision, '--', ignore_path):
        if (context != '.') or not source_git(repository_root, 'ls-tree', source_revision, '--', '.dockerignore'):
            return [dockerfile, context]

        ignore_path = '.dockerignore'

    sources = (
        _root_context_sources(repository_root, source_revision=source_revision, ignore_path=ignore_path)
        if context == '.' else [context]
    )

    return [dockerfile, ignore_path, *sources]


def capture_target(
    *,
    repository_root: Path,
    source_revision: str,
    bake_target: dict[str, Any],
    capture_directory: Path,
    release_root: Path | None = None,
    hub_inputs: Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Preserve committed source, explicit Gitlinks and BuildKit ignore ownership."""
    (repository_root, capture_directory) = (Path(repository_root).resolve(strict=True), Path(capture_directory))
    source_selectors = []
    declared_contexts = {'context': bake_target.get('context', '.')}

    declared_contexts.update(
        {
            ('contexts.' + context_name): context_value
            for (context_name, context_value) in bake_target.get('contexts', {}).items()
        }
    )

    captured_target = dict(bake_target)
    captured_target['contexts'] = dict(bake_target.get('contexts', {}))
    source_directory = capture_directory / 'source'
    context_paths = {}
    dockerfile_relative_path = bake_target.get('dockerfile', 'Dockerfile')

    shared_python_recipe = (
        (release_root is not None) and
        (
            Path(dockerfile_relative_path) == (release_root / 'images/python.Dockerfile')
        )
    )

    runner_uses_named_contexts = shared_python_recipe and (bake_target.get('target') == 'runner')

    for (context_name, context_value) in declared_contexts.items():
        if (
            (context_name != 'context') and
            (release_root is not None) and
            (hub_inputs is not None) and
            Path(context_value).is_relative_to(release_root)
        ):
            relative_context = resolve_context_path(release_root, context_value)
            captured_target['contexts'][context_name.removeprefix('contexts.')] = str(hub_inputs / relative_context)

            continue

        if context_name == 'contexts.hub':
            raise ValueError('Cannot capture the hub build context: it must name this command\'s authenticated release or a subtree.')

        if context_value.startswith('target:'):
            raise ValueError(f'Cannot capture context {context_name}: declare an immutable image or source context instead of unresolved Bake dependency {context_value}')

        if context_value.startswith('docker-image://'):
            if not (context_name != 'context'):
                raise ValueError('Primary context must be a local filesystem context')

            image_identity.immutable_image(context_value.removeprefix('docker-image://'))
            continue

        relative_path = resolve_context_path(repository_root, context_value)

        context_paths[context_name] = relative_path

        if context_name != 'context':
            source_selectors.append(relative_path)

    primary_context = context_paths['context']

    if shared_python_recipe:
        if hub_inputs is None:
            raise ValueError('Cannot capture the shared Python recipe without the operation\'s retained hub inputs.')

        if runner_uses_named_contexts:
            del context_paths['context']  # The shared runner has an empty primary context.
        else:
            source_selectors.append(primary_context)

        captured_dockerfile = hub_inputs / 'images/python.Dockerfile'
    else:
        dockerfile_path = resolve_context_path(repository_root, str(Path(primary_context) / dockerfile_relative_path))

        source_selectors.extend(
            _recipe_sources(
                repository_root,
                source_revision=source_revision,
                context=primary_context,
                dockerfile=dockerfile_path,
            )
        )

        captured_dockerfile = source_directory / dockerfile_path

    capture_directory.mkdir(mode=0o755)

    source_inventory = materialize_git(
        repository_root=repository_root,
        source_revision=source_revision,
        capture_directory=source_directory,
        source_selectors=sorted(set(source_selectors)),
    )

    source_inventory.extend(
        _capture_gitlinks(
            repository_root=repository_root,
            source_directory=source_directory,
            inventory=source_inventory,
            context_paths=set(context_paths.values()),
        )
    )

    if runner_uses_named_contexts:
        empty_context = capture_directory / 'empty'

        empty_context.mkdir()
        captured_target['context'] = str(empty_context)
    else:
        captured_target['context'] = str(source_directory / primary_context)

    captured_target['dockerfile'] = str(captured_dockerfile)

    for (context_name, relative_path) in context_paths.items():
        if context_name != 'context':
            captured_target['contexts'][context_name.removeprefix('contexts.')] = str(source_directory / relative_path)

    return (captured_target, source_inventory)


def capture_declaration(*, repository_root: Path, run_directory: Path, package_action: str) -> None:
    """Build from committed declarations; dependency editing captures current intent."""
    captured_inputs = run_directory / 'inputs'
    source_revision = read_record(captured_inputs / 'request.json')['revision']

    if package_action == 'build':
        declaration_inventory = materialize_git(
            repository_root=repository_root,
            source_revision=source_revision,
            capture_directory=captured_inputs / 'declaration',
            source_selectors=['compose/images.yaml', 'hub/release.json'],
        )

        capture_hub(repository_root=captured_inputs / 'declaration', operation_run=run_directory)
    else:
        declaration_sha256 = artifacts.copy_input(
            input_path=repository_root / 'compose/images.yaml',
            captured_path=captured_inputs / 'declaration/compose/images.yaml',
        )

        declaration_inventory = [{'path': 'compose/images.yaml', 'sha256': declaration_sha256}]

    write_record(
        captured_inputs / 'sources.json',
        {
            'declaration': declaration_inventory,
            'contexts': [],
            'hub': read_record(captured_inputs / 'request.json')['hub'],
        },
    )


def _producer_contexts(
    *,
    producer_inputs: dict[str, Any],
    bake_target: dict[str, Any],
    retained_runs: dict[str, RetainedRun],
    engine_endpoint: str,
) -> tuple[dict[str, str], list[str]]:
    """Bind build arguments and select all producer paths from the same history."""
    borrowed_paths = {}
    producer_names = []

    for (context_name, producer_input) in producer_inputs.items():
        operation_name = producer_input['operation']
        profile_name = producer_input['profile']
        producer_run = latest_success(retained_runs, operation_name=operation_name, engine_endpoint=engine_endpoint, profile_name=profile_name)

        if producer_run is None:
            raise NoMatchingBuildError(f'Cannot borrow {context_name}. No successful {operation_name=} for {profile_name=} on {engine_endpoint=}.')

        if context_name in bake_target['contexts']:
            raise ValueError(f'Cannot borrow build context {context_name}: it is also declared as a static context')

        requested_path = PurePosixPath(producer_input['path'])

        if not (not requested_path.is_absolute() and ('..' not in requested_path.parts)):
            raise ValueError(f'Cannot borrow build context {context_name}: path must stay within its producing run')

        borrowed_directory = (producer_run.run_directory / requested_path).resolve(strict=True)

        if not (borrowed_directory.is_dir() and borrowed_directory.is_relative_to(producer_run.run_directory)):
            raise ValueError(f'Cannot borrow build context {context_name}: selected output is not a directory inside its run')

        borrowed_paths[context_name] = str(borrowed_directory)

        producer_names.append(producer_run.run_directory.name)

        for (argument_name, fact_name) in producer_input.get('args', {}).items():
            bake_target.setdefault('args', {})[argument_name] = str(producer_run.output_facts[fact_name])

    return (borrowed_paths, producer_names)


def capture_contexts(*, repository_root: Path, run_directory: Path, profile_name: str) -> None:
    """Replace mutable source roots with the selected committed capture."""
    captured_inputs = run_directory / 'inputs'
    build_request = read_record(captured_inputs / 'request.json')
    bake_target = json.loads((captured_inputs / 'target.json').read_text())['target'][profile_name]

    (captured_target, context_inventory) = capture_target(
        repository_root=repository_root,
        source_revision=build_request['revision'],
        bake_target=bake_target,
        capture_directory=captured_inputs / 'source-capture',
        release_root=Path(os.environ['HUB_RELEASE_ROOT']),
        hub_inputs=captured_inputs / 'hub',
    )

    declared_service = read_record(captured_inputs / 'compose.json')['x-build-targets'][profile_name]
    producer_inputs = declared_service.get('x-build-inputs', {})
    source_inventory = read_record(captured_inputs / 'sources.json')
    borrowed_paths = {}
    retained_runs = None

    if producer_inputs:
        with run_lock(repository_root) as run_parent:
            (retained_runs, _) = run_snapshot(run_parent)

            (borrowed_paths, producer_names) = _producer_contexts(
                producer_inputs=producer_inputs,
                bake_target=captured_target,
                retained_runs=retained_runs,
                engine_endpoint=build_request['engine'],
            )

            current_request = retained_runs[run_directory.name].request_facts
            current_request['dependencies'] = list(dict.fromkeys([*current_request['dependencies'], *producer_names]))

            write_record(captured_inputs / 'request.json', current_request)

        # The recorded dependencies now protect these paths without the history lock.
        captured_target['contexts'].update(borrowed_paths)

        source_inventory['producers'] = artifacts.producer_digests(borrowed_paths)

    artifacts.write_arguments(captured_inputs / 'borrowed-contexts.argv', list(borrowed_paths.values()))
    _resolve_image_contexts(captured_target, image_identity.image_resolver(repository_root, build_request['engine'], retained_runs=retained_runs))

    source_inventory['contexts'] = context_inventory

    write_record(captured_inputs / 'sources.json', source_inventory)

    environment_plan(run_directory, profile_name, captured_target)

    with run_lock(repository_root):
        build_request = read_record(captured_inputs / 'request.json')
        build_request['source_sha256'] = artifacts.digest(captured_inputs / 'sources.json')
        build_request['bake_sha256'] = artifacts.digest(captured_inputs / 'bake.json')

        if read_record(captured_inputs / 'package.json') is not None:
            build_request['environment_inputs'] = {
                'requirements': (captured_inputs / 'scratch/install.txt').read_text(),
                'os_archives': read_record(captured_inputs / 'os-archives.json'),
            }

        build_request['shared_inputs'] = _shared_build_inputs(
            captured_inputs,
            read_record(captured_inputs / 'bake.json')['target'],
            hub_inputs=captured_inputs / 'hub',
            python_recipe=captured_inputs / 'python.Dockerfile',
            build_request=build_request,
        )

        write_record(captured_inputs / 'request.json', build_request)


def _environment_targets(
    captured_inputs: Path,
    profile_name: str,
    *,
    captured_target: dict[str, Any] | None,
    checked_environment: tuple[dict[str, Any], dict[str, Any]] | None,
    resolver: bool = False,
) -> dict[str, Any]:
    """Derive the complete offline Bake graph without reading or writing files."""
    captured_target = deepcopy(captured_target)

    if checked_environment is None:
        # The domain Dockerfile owns its non-Python assembly. The transaction
        # still fixes captured context, offline execution and exact publication.
        if captured_target is None:
            raise ValueError(f'Cannot build {profile_name}: a non-Python target needs a Dockerfile recipe')

        captured_target['network'] = 'none'
        captured_target['pull'] = False

        return {profile_name: captured_target}

    (environment_inputs, observed_base) = checked_environment

    if not (observed_base.get('id') == environment_inputs['base-id']):
        raise ValueError('Cannot select the build platform: the inspected image differs from the selected base image.')

    recipe_path = captured_inputs / 'python.Dockerfile'
    base_platform = observed_base['os'] + '/' + observed_base['architecture']
    empty_context = captured_inputs / 'empty'

    environment_target = {
        'context': str(empty_context),
        'dockerfile': str(recipe_path),
        'args': {'PYTHON_BASE': environment_inputs['base-id']},
        'network': 'none',
        'pull': False,
        'platforms': [base_platform],
    }

    if resolver:
        if not ('resolver' in environment_inputs):
            raise ValueError('Cannot resolve packages: declare the pinned uv image in x-package.resolver or --resolver')

        environment_target.update(
            target='resolver',
            contexts={'uv': 'docker-image://' + environment_inputs['resolver-id']}
        )

        return {'resolver': environment_target}

    environment_target.update(
        target='installed',
        contexts={
            'platform_wheels': str(captured_inputs / 'installation/platform'),
            'portable_wheels': str(captured_inputs / 'installation/portable'),
            'os_packages': str(captured_inputs / 'os_packages'),
        },
    )

    if captured_target is None:
        # A library/tool suite needs the complete environment itself; it has no
        # application assembly and therefore needs no placeholder Dockerfile.
        return {profile_name: environment_target}

    requested_platforms = captured_target.get('platforms') or [base_platform]

    if not (requested_platforms == [base_platform]):
        raise ValueError(f'Cannot build {profile_name}: Bake requests {requested_platforms}, but this complete environment was checked in {base_platform}; resolve and build on the selected target platform')

    captured_target['platforms'] = [base_platform]

    if not ('environment' not in captured_target.get('contexts', {})):
        raise ValueError('Cannot build: the environment context is supplied by the common complete-lock stage')

    environment_name = profile_name + '-environment'
    captured_target['contexts']['environment'] = 'target:' + environment_name

    # The common multi-stage recipe parses its base ARG even when the selected
    # assembly inherits the prepared environment through a named context.
    captured_target.setdefault('args', {})['PYTHON_BASE'] = environment_inputs['base-id']

    captured_target['network'] = 'none'
    captured_target['pull'] = False

    return {environment_name: environment_target, profile_name: captured_target}


def environment_plan(
    operation_run: Path,
    profile_name: str,
    captured_target: dict[str, Any] | None = None,
    *,
    resolver: bool = False
) -> None:
    """Capture recipe files and publish the single offline environment plan."""
    captured_inputs = operation_run / 'inputs'
    environment_inputs = read_record(captured_inputs / 'package.json')
    checked_environment = None

    if environment_inputs is not None:
        checked_environment = (environment_inputs, read_record(captured_inputs / 'base-observed'))
        recipe_path = captured_inputs / 'python.Dockerfile'

        if not recipe_path.exists():
            artifacts.copy_input(input_path=captured_inputs / 'hub/images/python.Dockerfile', captured_path=recipe_path)

        (captured_inputs / 'empty').mkdir(exist_ok=True)

    targets = _environment_targets(
        captured_inputs,
        profile_name,
        captured_target=captured_target,
        checked_environment=checked_environment,
        resolver=resolver,
    )

    plan_filename = 'resolver-bake.json' if resolver and (checked_environment is not None) else 'bake.json'

    write_record(captured_inputs / plan_filename, {'target': targets})


def _retention_tag(operation_run: Path, profile_name: str) -> str:
    """Never rebind the only private reference to an earlier build during Bake."""
    checkout_root = operation_run.parent.parent
    captured_inputs = operation_run / 'inputs'
    base_tag = image_identity.build_output_tag(checkout_root, profile_name)
    private_repository = base_tag.rsplit(':', 1)[0]
    tag_bindings = {}

    for inventory_line in (captured_inputs / 'image-digests.before.jsonl').read_text().splitlines():
        inventory_entry = json.loads(inventory_line)

        if (inventory_entry['Repository'] != private_repository) or (inventory_entry['Tag'] == '<none>'):
            continue

        private_tag = private_repository + ':' + inventory_entry['Tag']
        observed_id = image_identity.image_id(inventory_entry['ID'])

        if tag_bindings.setdefault(private_tag, observed_id) != observed_id:
            raise ValueError(f'Cannot retain {profile_name}: conflicting Docker image IDs for {private_tag}. Retry the build.')

    # Only a redundant, previously published claim may be reused. A name in
    # our namespace alone proves neither ownership nor the current binding.
    if len(tag_bindings) > len(set(tag_bindings.values())):
        engine_endpoint = read_record(captured_inputs / 'request.json')['engine']

        with run_lock(checkout_root) as run_parent:
            (retained_runs, _) = run_snapshot(run_parent)

        published_aliases = {
            (image_id, image_alias)
            for retained_run in retained_runs.values()
            if retained_run.request_facts['engine'] == engine_endpoint
            for (_, image_id, image_alias) in unretired_image_facts(retained_run)
        }

        retained_ids = set()

        for (private_tag, image_id) in sorted(tag_bindings.items()):
            if (image_id, private_tag) not in published_aliases:
                continue

            if image_id in retained_ids:
                return private_tag

            retained_ids.add(image_id)

    suffix = 0
    available_tag = base_tag

    while available_tag in tag_bindings:
        suffix += 1
        available_tag = f'{base_tag}-{suffix}'

    return available_tag


def prepare_build_aliases(operation_run: Path, plan_filename: str, profile_name: str) -> None:
    """Bind captured image IDs to temporary local references BuildKit can resolve.

    Image IDs remain the input authority. The shell admits each temporary tag
    before building and removes it only after the build has settled.
    """
    captured_inputs = operation_run / 'inputs'
    build_plan = read_record(captured_inputs / plan_filename)
    image_aliases: dict[str, str] = {}

    output_target = build_plan['target'][profile_name]
    retention_tag = _retention_tag(operation_run, profile_name)
    output_target['tags'] = list(dict.fromkeys([*output_target.get('tags', []), retention_tag]))

    for target_plan in build_plan['target'].values():
        for (context_name, context_reference) in target_plan.get('contexts', {}).items():
            if context_reference.startswith('docker-image://'):
                source_image = image_identity.image_id(context_reference.removeprefix('docker-image://'))

                image_aliases.setdefault(
                    source_image,
                    f'nmr-provider-tools/build-input:{operation_run.name}-{Path(plan_filename).stem}-{len(image_aliases)}',
                )

                target_plan['contexts'][context_name] = 'docker-image://' + image_aliases[source_image]

        if 'PYTHON_BASE' in target_plan.get('args', {}):
            source_image = image_identity.image_id(target_plan['args']['PYTHON_BASE'])

            image_aliases.setdefault(
                source_image,
                f'nmr-provider-tools/build-input:{operation_run.name}-{Path(plan_filename).stem}-{len(image_aliases)}',
            )

            target_plan['args']['PYTHON_BASE'] = image_aliases[source_image]

    artifacts.write_arguments(
        captured_inputs / 'build-aliases.argv',
        [
            argument
            for (image_identifier, image_alias) in image_aliases.items()
            for argument in (image_identifier, image_alias)
        ],
    )

    write_record(captured_inputs / 'build-execution.json', build_plan)


def failed_build_refs(operation_run: Path, profile_name: str, prior_native_groups: list[str]) -> tuple[str, list[str]]:
    """Bind one native Bake group to every target in the captured dependency graph."""
    native_refs_directory = operation_run / 'logs/native-buildx/refs'

    new_native_groups: list[Path] = [
        native_group_path
        for native_group_path in (native_refs_directory / '__group__').iterdir()
        if native_group_path.name not in prior_native_groups
    ]

    if (len(new_native_groups) != 1) or (re.fullmatch(r'[a-z0-9]+', new_native_groups[0].name) is None):
        reconciliation_error = (
            f'Cannot settle failed image build for {profile_name!r}: observed {len(new_native_groups)} new native Bake groups; '
            f'expected one group with an exact identifier'
        )

        raise ValueError(reconciliation_error)

    native_group_path = new_native_groups[0]
    native_group = read_record(native_group_path)
    native_ref_ids = native_group['Refs']

    if (native_group['Targets'] != [profile_name]) or not isinstance(native_ref_ids, list) or (not native_ref_ids):
        reconciliation_error = (
            f'Cannot settle failed image build for {profile_name!r}: native group {native_group_path.name!r} '
            f'has targets {native_group["Targets"]!r} and refs {native_ref_ids!r}; expected the requested target and nonempty refs'
        )

        raise ValueError(reconciliation_error)

    if (
        any(
            (not isinstance(native_ref, str) or (re.fullmatch(r'[a-z0-9]+', native_ref) is None))
            for native_ref in native_ref_ids
        ) or
        (len(set(native_ref_ids)) != len(native_ref_ids))
    ):
        reconciliation_error = (
            f'Cannot settle failed image build for {profile_name!r}: '
            f'{len(native_ref_ids)} native refs contain invalid or duplicate identifiers'
        )

        raise ValueError(reconciliation_error)

    captured_targets: dict[str, dict[str, Any]] = read_record(operation_run / 'inputs/build-execution.json')['target']
    expected_targets: set[str] = set()
    pending_targets: list[str] = [profile_name]

    while pending_targets:
        target_name = pending_targets.pop()

        if target_name in expected_targets:
            continue

        expected_targets.add(target_name)

        for context_reference in captured_targets[target_name].get('contexts', {}).values():
            if context_reference.startswith('target:'):
                pending_targets.append(context_reference.removeprefix('target:'))

    observed_targets: set[str] = set()

    for native_ref in native_ref_ids:
        ref_state = read_record(native_refs_directory / 'default/default' / native_ref)
        target_name = ref_state['Target']

        if (
            (ref_state['GroupRef'] != native_group_path.name) or
            (target_name not in expected_targets) or
            (target_name in observed_targets)
        ):
            reconciliation_error = (
                f'Cannot settle failed image build for {profile_name!r}: ref {native_ref!r} names '
                f'group {ref_state["GroupRef"]!r}, target {target_name!r}; '
                f'expected group {native_group_path.name!r} and one ref per target {sorted(expected_targets)!r}'
            )

            raise ValueError(reconciliation_error)

        captured_target = captured_targets[target_name]
        context_path = Path(captured_target['context']).resolve(strict=True)
        dockerfile_path = (context_path / captured_target['dockerfile']).resolve(strict=True)

        if (ref_state['LocalPath'] != str(context_path)) or (ref_state['DockerfilePath'] != str(dockerfile_path)):
            reconciliation_error = (
                f'Cannot settle failed image build for {profile_name!r}: ref {native_ref!r} '
                f'context or Dockerfile differs from captured target {target_name!r}'
            )

            raise ValueError(reconciliation_error)

        observed_targets.add(target_name)

    if observed_targets != expected_targets:
        reconciliation_error = (
            f'Cannot settle failed image build for {profile_name!r}: native refs cover targets {sorted(observed_targets)!r}; '
            f'expected all captured dependencies {sorted(expected_targets)!r}'
        )

        raise ValueError(reconciliation_error)

    return (native_group_path.name, native_ref_ids)


def settle_failed_build(operation_run: Path, profile_name: str, prior_native_groups: list[str]) -> None:
    """Admit terminal Moby solves without publishing a successful image result."""
    (native_group_ref, native_ref_ids) = failed_build_refs(operation_run, profile_name, prior_native_groups)
    history_observations = operation_run / 'logs/buildx-observed' / native_group_ref
    builder_inspection = read_regular_file(history_observations / 'driver.txt')[0].decode()

    (builder_header, nodes_separator, node_inspections) = builder_inspection.partition('\n'
        'Nodes:\n')

    builder_names: list[str] = re.findall(r'^Name:[ \t]+([^\s]+)[ \t]*$', builder_header, re.MULTILINE)
    builder_drivers: list[str] = re.findall(r'^Driver:[ \t]+([^\s]+)[ \t]*$', builder_header, re.MULTILINE)
    node_names: list[str] = re.findall(r'^Name:[ \t]+([^\s]+)[ \t]*$', node_inspections, re.MULTILINE)

    # Moby loads inside the engine solve. Other drivers may load into Docker
    # afterward, so their terminal solve history cannot retire that borrower.
    if (
        (not nodes_separator) or
        (builder_names != ['default']) or
        (builder_drivers != ['docker']) or
        (node_names != ['default'])
    ):
        reconciliation_error = (
            f'Cannot settle failed image build for {profile_name!r}: observed builders {builder_names!r}, '
            f'drivers {builder_drivers!r}, nodes {node_names!r}; expected single-node default Docker driver'
        )

        raise ValueError(reconciliation_error)

    for native_ref in native_ref_ids:
        engine_outcome = read_record(history_observations / (native_ref + '.json'))

        if (
            (engine_outcome['Ref'] != native_ref) or
            (type(engine_outcome['CompletedAt']) is not int) or
            (engine_outcome['CompletedAt'] <= 0) or
            (engine_outcome['Status'] not in {'completed', 'failed', 'canceled'})
        ):
            reconciliation_error = (
                f'Cannot settle failed image build for {profile_name!r}: expected terminal ref {native_ref!r}; '
                f'observed ref {engine_outcome["Ref"]!r}, status {engine_outcome["Status"]!r}, '
                f'completion {engine_outcome["CompletedAt"]!r}'
            )

            raise ValueError(reconciliation_error)


def capture_tests(*, repository_root: Path, operation_run: Path) -> None:
    """Retain editable test source before choosing its declared environment."""
    captured_inputs = operation_run / 'inputs'

    source_digest = materialize_checkout(
        repository_root=repository_root,
        capture_directory=captured_inputs / 'repository'
    )

    capture_hub(repository_root=captured_inputs / 'repository', operation_run=operation_run)

    # The suite engine belongs to the captured dependency, not the domain tree.
    artifacts.copy_input(
        input_path=captured_inputs / 'hub/hub/test_suite.py',
        captured_path=captured_inputs / 'test_suite.py',
    )

    write_record(operation_run / 'tests.json', {'source_sha256': source_digest})


def _builds_test_environment(service: dict[str, Any]) -> bool:
    """Identify library tests that need a wheel pool and a writer lease."""

    return ('x-package' in service) and ('build' not in service)


def select_test_image(*, repository_root: Path, operation_run: Path, profile_name: str) -> None:
    """Use the published application image or build the declared library environment."""
    captured_inputs = operation_run / 'inputs'
    selected_service = read_record(captured_inputs / 'images.json')['x-build-targets'][profile_name]
    engine_endpoint = read_record(captured_inputs / 'request.json')['engine']

    if _builds_test_environment(selected_service):
        (captured_inputs / 'test-environment.profile').write_text(profile_name + '\n')
    elif 'build' in selected_service:
        (captured_inputs / 'test-image.id').write_text(
            current_build_image(
                repository_root,
                profile_name,
                engine_endpoint,
                selection_run=operation_run,
                provenance_path=captured_inputs / 'test-image.source.json',
            )
            + '\n'
        )
    else:
        resolve_image = image_identity.image_resolver(repository_root, engine_endpoint)

        (captured_inputs / 'test-image.id').write_text(resolve_image(selected_service['image']) + '\n')


def _published_image_id(
    build_facts: dict[str, Any],
    *,
    profile_name: str,
    build_directory: Path,
    provenance_path: Path | None,
) -> str:
    """Aliases must identify one immutable output before recording provenance."""
    selected_ids = {image_identity.image_id(output['id']) for output in build_facts['images']}

    if not (len(selected_ids) == 1):
        raise ValueError(f'Cannot select {profile_name}: its build output must name exactly one image')

    selected_id = next(iter(selected_ids))

    if provenance_path is not None:
        build_request = read_record(build_directory / 'inputs/request.json')

        write_record(
            provenance_path,
            {'run': build_directory.name, 'revision': build_request['revision'], 'image': selected_id},
        )

    return selected_id


def selected_build_image(
    repository_root: Path,
    profile_name: str,
    engine_endpoint: str,
    *,
    provenance_path: Path | None = None
) -> str:
    """Select the single immutable image published for the requested environment."""

    with selected_output(repository_root, 'build', engine_endpoint, profile_name) as (record_path, build_facts):
        return _published_image_id(
            build_facts,
            profile_name=profile_name,
            build_directory=record_path.parent,
            provenance_path=provenance_path,
        )


def _resolve_image_contexts(target: dict[str, Any], resolve: Callable[[str], str]) -> None:
    """Bind immutable named contexts through the acquisition owner once."""

    for (context_name, reference) in target.get('contexts', {}).items():
        if reference.startswith('docker-image://'):
            target['contexts'][context_name] = 'docker-image://' + resolve(reference.removeprefix('docker-image://'))


def _rebase_build_target(
    captured_target: dict[str, Any],
    source_capture: Path,
    hub_inputs: Path,
    recorded_inputs: Path,
) -> dict[str, Any]:
    """Relocate only captured source and SDK paths into a prior run namespace."""

    def captured_path(value: str) -> str:
        path = Path(value)

        if path.is_relative_to(source_capture):
            return str(recorded_inputs / 'source-capture' / path.relative_to(source_capture))

        if path.is_relative_to(hub_inputs):
            return str(recorded_inputs / 'hub' / path.relative_to(hub_inputs))

        raise ValueError(f'Cannot rebase build {value=}: it is outside its captured source and SDK')

    semantic_target = deepcopy(captured_target)
    semantic_target['context'] = captured_path(captured_target['context'])
    semantic_target['dockerfile'] = captured_path(captured_target['dockerfile'])

    semantic_target['contexts'] = {
        name: (reference if reference.startswith('docker-image://') else captured_path(reference))
        for (name, reference) in captured_target.get('contexts', {}).items()
    }

    return semantic_target


def _shared_build_inputs(
    plan_inputs: Path,
    targets: dict[str, Any],
    *,
    hub_inputs: Path,
    python_recipe: Path,
    build_request: dict[str, Any],
) -> dict[str, Any]:
    """Capture SDK bytes supplied to the actual graph, independent of release tags."""
    recipes = {}
    contexts = {}
    environment_builder = None
    environment = None

    for (name, target) in targets.items():
        recipe = Path(target['dockerfile'])

        if recipe == (plan_inputs / 'python.Dockerfile'):
            recipes[name] = artifacts.digest(python_recipe)

            if 'environment_inputs' in build_request:
                environment = complete_environment.installation_plan(
                    build_request['wheels'],
                    **build_request['environment_inputs']
                )
            else:
                # Compacted older records lack the exact ordered installation map.
                environment_builder = artifacts.digest(Path(complete_environment.__file__))
        elif recipe.is_relative_to(plan_inputs / 'hub'):
            relative_recipe = resolve_context_path(hub_inputs, recipe.relative_to(plan_inputs / 'hub').as_posix())
            recipes[name] = artifacts.digest(hub_inputs / relative_recipe)

        for (context_name, reference) in target.get('contexts', {}).items():
            context = Path(reference)

            if context.is_relative_to(plan_inputs / 'hub'):
                relative_context = resolve_context_path(hub_inputs, context.relative_to(plan_inputs / 'hub').as_posix())
                contexts.setdefault(name, {})[context_name] = artifacts.tree_inputs(hub_inputs / relative_context)

    shared_inputs = {'recipes': recipes, 'contexts': contexts}

    if environment is not None:
        shared_inputs['environment'] = environment
    else:
        shared_inputs['environment_builder'] = environment_builder

    return shared_inputs


def _untagged_targets(targets: dict[str, Any]) -> dict[str, Any]:
    """Output locators do not change the bytes produced by a Bake graph."""

    return {
        name: {
            key: value
            for (key, value) in target.items()
            if key != 'tags'
        }
        for (name, target) in targets.items()
    }


def _package_image_inputs(repository_root: Path, service: dict[str, Any]) -> dict[str, Any] | None:
    """Use package producer defaults; resolution tools do not enter images."""

    if 'x-package' not in service:
        return None

    package = dict(service['x-package'])

    package.pop('resolver', None)

    return complete_environment.normalize_package_declaration(
        repository_root=repository_root,
        declaration_directory=repository_root / 'compose',
        package_declaration=package,
    )


class NoMatchingBuildError(ValueError):
    """No retained build matches the current inputs of a declared profile."""

    def __init__(self, reason: str, *, recovery: str = '') -> None:
        """Keep the input diagnosis reusable when a deployment supplies one recovery command."""
        self.reason = reason

        super().__init__(f'{reason} {recovery}' if recovery else reason)


def _verified_build_record(record_path: Path, *, expected_sha256: object) -> dict:
    """Reject a substituted plan or inventory before it can qualify an earlier image."""
    record_bytes = read_record_bytes(record_path)
    observed_sha256 = hashlib.sha256(record_bytes).hexdigest()

    if not (observed_sha256 == expected_sha256):
        raise ValueError(f'Cannot reuse {record_path}. SHA-256 {observed_sha256} does not match the build request. Check the retained build records.')

    return json.loads(record_bytes.decode())


def _selection_directory(operation_run: Path, profile_name: str) -> Path:
    if not (profile_name and (Path(profile_name).name == profile_name) and (profile_name not in ('.', '..'))):
        raise ValueError(f'Cannot select {profile_name=}: expected one local profile name')

    profile_directory = operation_run / 'inputs/image-selection' / profile_name

    profile_directory.mkdir(parents=True, exist_ok=True)

    return profile_directory


def _package_mismatch(
    repository_root: Path,
    *,
    declared_package: dict[str, Any],
    retained_package: dict[str, Any],
    current_base: str,
    retained_os_digest: str | None,
) -> str | None:
    """Report changes to valid inputs. Contradictory evidence is a hard failure."""
    if retained_package['base-id'] != current_base:
        return 'base image'

    lock_path = repository_root / declared_package['lock']

    if not (retained_package['lock'] == declared_package['lock']):
        raise ValueError(f'Cannot verify {lock_path}: the retained build names a different lock')

    declared_os_lock = declared_package.get('os-packages')
    retained_os_lock = retained_package.get('os-packages')

    if not (retained_os_lock == declared_os_lock):
        raise ValueError(f'Cannot verify OS package lock: {retained_os_lock=} disagrees with {declared_os_lock=}')

    # Check and parse the same bytes. A changed lock is a normal cache miss.
    lock_bytes = read_regular_file(lock_path)[0]

    if hashlib.sha256(lock_bytes).hexdigest() != retained_package['previous_lock_sha256']:
        return 'complete environment lock'

    input_hashes = retained_package['input_hashes']

    if not complete_environment.lock_matches_inputs(
        json.loads(lock_bytes),
        input_hashes=input_hashes,
        dependency_groups=declared_package['groups'],
    ):
        raise ValueError(
            f"Cannot verify retained inputs for {declared_package['project']}: "
            f"the dependency hashes or groups disagree with {lock_path}"
        )

    for (dependency_path, expected_digest) in input_hashes.items():
        if artifacts.digest(repository_root / dependency_path) != expected_digest:
            return f'dependency inputs ({dependency_path=})'

    if (declared_os_lock is not None) and (artifacts.digest(repository_root / declared_os_lock) != retained_os_digest):
        return 'OS package lock'

    return None


def current_build_image(
    repository_root: Path,
    profile_name: str,
    engine_endpoint: str,
    *,
    selection_run: Path,
    provenance_path: Path | None = None,
) -> str:
    """Select a published image whose actual role inputs still match this call.

    The shell owner renders current Compose/Bake declarations under its lease.
    Failed attempts do not invalidate an unchanged successful image; changed
    source, recipe or dependencies cannot fall back to an unrelated success.
    """

    captured = _BuildSelection(
        repository_root=repository_root,
        profile_name=profile_name,
        engine_endpoint=engine_endpoint,
        selection_run=selection_run,
    )

    with run_lock(repository_root) as retained_parent:
        return captured.select(*run_snapshot(retained_parent), provenance_path=provenance_path)


class _BuildSelection:
    """Capture a profile before locking history. Resolve it once against the locked snapshot."""

    def __init__(
        self,
        *,
        repository_root: Path,
        selection_run: Path,
        profile_name: str,
        engine_endpoint: str,
        bake_targets: dict[str, Any] | None = None,
    ) -> None:
        directory = _selection_directory(selection_run, profile_name)
        inputs = selection_run / 'inputs'
        request = read_record(inputs / 'request.json')
        recorded_engine = request['engine']

        if not (engine_endpoint == recorded_engine):
            raise ValueError(f'Cannot select {profile_name=}: {engine_endpoint=} differs from the recorded engine {recorded_engine!r}')

        current_pin = read_pin(repository_root / 'hub/release.json')

        if not (request['hub'] == current_pin):
            raise ValueError(f'Cannot select {profile_name=}: this operation captured a different hub release from hub/release.json')

        if bake_targets is None:
            bake_targets = read_record(directory / 'target.json')['target']

        service = read_record(inputs / 'images.json')['x-build-targets'][profile_name]
        self.repository_root = repository_root
        self.profile_name = profile_name
        self.engine_endpoint = recorded_engine
        self.host_release = current_pin['version']
        self.hub_inputs = inputs / 'hub'
        self.capture_directory = directory / 'source-capture'
        self.producer_inputs = service.get('x-build-inputs', {})

        (self.target, self.inventory) = capture_target(
            repository_root=repository_root,
            source_revision=request['revision'],
            bake_target=bake_targets[profile_name],
            capture_directory=self.capture_directory,
            release_root=Path(os.environ['HUB_RELEASE_ROOT']),
            hub_inputs=self.hub_inputs,
        )

        self.package = _package_image_inputs(repository_root, service)

    def select(
        self,
        retained_runs: dict[str, RetainedRun],
        protected_runs: set[str],
        *,
        provenance_path: Path | None = None,
    ) -> str:
        """Choose the latest matching build while its evidence is locked."""
        profile_name = self.profile_name
        engine_endpoint = self.engine_endpoint
        resolve_image = image_identity.image_resolver(self.repository_root, engine_endpoint, retained_runs=retained_runs)

        _resolve_image_contexts(self.target, resolve_image)
        current_base = resolve_image(self.package['base']) if self.package is not None else None

        (borrowed_paths, _) = _producer_contexts(
            producer_inputs=self.producer_inputs,
            bake_target=self.target,
            retained_runs=retained_runs,
            engine_endpoint=engine_endpoint,
        )

        producer_hashes = artifacts.producer_digests(borrowed_paths)

        build_candidates = sorted(
            (
                retained_run
                for retained_run in retained_runs.values()
                if retained_run.successful_for(
                    operation_name='build',
                    engine_endpoint=engine_endpoint,
                    profile_name=profile_name,
                )
            ),
            key=lambda retained_run: retained_run.completion_order,
            reverse=True,
        )

        rejected_inputs = set()

        for candidate in build_candidates:
            mismatch = self._mismatch(candidate, producer_hashes, protected_runs, current_base)

            if mismatch is not None:
                rejected_inputs.add(mismatch)
                continue

            return _published_image_id(
                candidate.output_facts,
                profile_name=profile_name,
                build_directory=candidate.run_directory,
                provenance_path=provenance_path,
            )

        candidate_count = len(build_candidates)
        host_release = self.host_release
        rejection_reasons = sorted(rejected_inputs)

        diagnosis = (
            f'First failed checks across candidates: {rejection_reasons=}.'
            if candidate_count
            else 'No successful build was retained for this profile on the selected engine.'
        )

        raise NoMatchingBuildError(
            f'Cannot select {profile_name=}: no successful retained image matches the current inputs. '
            f'{candidate_count=}, {host_release=}. {diagnosis}',
            recovery=(
                f'Run make build PROFILE={shlex.quote(profile_name)} with the same DOCKER_CONTEXT'
                + (' and a complete WHEELHOUSE.' if self.package is not None else '.')
            ),
        )

    def _mismatch(
        self,
        candidate: RetainedRun,
        producer_hashes: dict[str, str],
        protected_runs: set[str],
        current_base: str | None,
    ) -> str | None:
        """Return the first difference. Corrupt evidence must still raise."""
        (build_directory, build_request, build_facts, _completed) = candidate
        profile_name = self.profile_name

        # A retired ID cannot be selected, and released source payload is
        # no longer evidence for this current-input comparison.
        if (build_facts.get('images_retired') is True) or (build_facts.get('inputs_released') is True):
            return 'released or retired evidence'

        # Legacy records lack the actual input footprint needed for replay.
        # Do not interpret their captured layout through the current reader.
        if 'shared_inputs' not in build_request:
            return 'missing shared build inputs'

        build_inputs = build_directory / 'inputs'

        # Older retention passes had no release marker. Missing historical
        # evidence cannot qualify a candidate; protected or corrupt evidence
        # still fails at its normal reader.
        try:
            prior_service = read_record(build_inputs / 'compose.json')['x-build-targets'][profile_name]
            prior_sources = _verified_build_record(build_inputs / 'sources.json', expected_sha256=build_request.get('source_sha256'))
            prior_targets = _verified_build_record(build_inputs / 'bake.json', expected_sha256=build_request.get('bake_sha256'))['target']
            prior_captured = prior_targets[profile_name]
            package_inputs = read_record(build_inputs / 'package.json')
            observed_base = read_record(build_inputs / 'base-observed') if package_inputs is not None else None

            prior_os_packages = (
                artifacts.digest(build_inputs / 'os-packages.lock')
                if (package_inputs is not None) and ('os-packages' in package_inputs)
                else None
            )
        except FileNotFoundError:
            if build_directory.name in protected_runs:
                raise

            return 'missing retained evidence'

        if (
            # Older declarations gave a bare path and selected archives from mutable cache state.
            isinstance(prior_service.get('x-package', {}).get('os-packages'), str) or
            (self.package != _package_image_inputs(self.repository_root, prior_service)) or
            (self.producer_inputs != prior_service.get('x-build-inputs', {}))
        ):
            return 'package or producer declarations'

        if prior_sources['contexts'] != self.inventory:
            return 'source contexts'

        if prior_sources.get('producers', {}) != producer_hashes:
            return 'producer outputs'

        recorded_inputs = build_directory.with_name(build_directory.name + '.in-progress') / 'inputs'

        package_recorded = (package_inputs is not None)
        package_declared = (self.package is not None)

        if not (package_recorded == package_declared):
            raise ValueError(f'Cannot select {profile_name=}: {package_recorded=} in {build_inputs / "package.json"} disagrees with {package_declared=}')

        if self.package is not None:
            mismatch = _package_mismatch(
                self.repository_root,
                declared_package=self.package,
                retained_package=package_inputs,
                current_base=current_base,
                retained_os_digest=prior_os_packages,
            )

            if mismatch is not None:
                return mismatch

        replayed_target = _rebase_build_target(
            self.target,
            self.capture_directory,
            self.hub_inputs,
            recorded_inputs,
        )

        # Equal inputs may have moved to another producer run. Compare the plan in its original namespace.
        replayed_target['contexts'].update({context_name: prior_captured['contexts'][context_name] for context_name in self.producer_inputs})

        replayed_targets = _environment_targets(
            recorded_inputs,
            profile_name,
            captured_target=replayed_target,
            checked_environment=(package_inputs, observed_base) if package_inputs is not None else None,
        )

        if _untagged_targets(replayed_targets) != _untagged_targets(prior_targets):
            return 'effective build plan'

        shared_inputs = _shared_build_inputs(
            recorded_inputs,
            replayed_targets,
            hub_inputs=self.hub_inputs,
            python_recipe=self.hub_inputs / 'images/python.Dockerfile',
            build_request=build_request,
        )

        if shared_inputs != build_request['shared_inputs']:
            return 'SDK build inputs'

        return None


def deployment_build_profiles(rendered: dict[str, Any], declarations: dict[str, Any]) -> dict[str, str]:
    """Join actual deployment images to unique authored build profiles."""
    profiles = {}

    for (service_name, service) in rendered['services'].items():
        matches = [
            name
            for (name, declaration) in declarations['x-build-targets'].items()
            if ('build' in declaration) and (declaration['image'] == service['image'])
        ]

        if len(matches) > 1:
            raise ValueError(f'Cannot select deployment service {service_name}: its image names multiple built profiles')

        if matches:
            profiles[service_name] = matches[0]
        else:
            image_identity.immutable_image(service['image'])

    return profiles


def deployment_image_override(service_profiles: dict[str, str], profile_images: dict[str, str]) -> dict[str, Any]:
    """Bind the selected immutable build outputs without authoring another roster."""

    return {
        'services': {
            service: {'image': image_identity.image_id(profile_images[profile]), 'pull_policy': 'never'}
            for (service, profile) in service_profiles.items()
        }
    }


def _deployment_selection_profiles(operation_run: Path) -> None:
    """Select the unique Bake targets for the rendered services."""
    inputs = operation_run / 'inputs'
    selection = inputs / 'image-selection'

    profiles = deployment_build_profiles(read_record(inputs / 'rendered.json'), read_record(inputs / 'images.json'))

    selection.mkdir(exist_ok=True)
    write_record(selection / 'services.json', profiles)
    artifacts.write_arguments(selection / 'profiles.argv', list(dict.fromkeys(profiles.values())))


def _deployment_images(
    operation_run: Path,
    services: dict[str, str],
    present: set[str] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Only known mismatches and confirmed engine absence authorize a rebuild."""
    profile_images = {}
    misses = {}

    if not services:
        return (profile_images, misses)

    repository_root = operation_run.parent.parent
    inputs = operation_run / 'inputs'
    engine_endpoint = read_record(inputs / 'request.json')['engine']
    bake_targets = read_record(inputs / 'image-selection/target.json')['target']

    selections = {
        profile: _BuildSelection(
            repository_root=repository_root,
            selection_run=operation_run,
            profile_name=profile,
            engine_endpoint=engine_endpoint,
            bake_targets=bake_targets,
        )
        for profile in dict.fromkeys(services.values())
    }

    with run_lock(repository_root) as retained_parent:
        snapshot = run_snapshot(retained_parent)

        for (profile_name, captured) in selections.items():
            try:
                selected_id = captured.select(*snapshot)
            except NoMatchingBuildError as missing_build:
                misses[profile_name] = missing_build.reason

                continue

            if (present is not None) and (selected_id not in present):
                misses[profile_name] = f'Image {selected_id} is absent from the selected engine.'
            else:
                profile_images[profile_name] = selected_id

    return (profile_images, misses)


def _deployment_selection_override(operation_run: Path, *, plan_build: bool = False) -> None:
    """Select once for either offline construction or strict deployment admission."""
    inputs = operation_run / 'inputs'
    selection = inputs / 'image-selection'
    services = read_record(selection / 'services.json')

    present = None

    if plan_build:
        present = {image_identity.image_id(line) for line in (selection / 'engine.ids').read_text().splitlines()}

    (profile_images, misses) = _deployment_images(operation_run, services, present)

    if plan_build:
        targets = read_record(inputs / 'images.json')['x-build-targets']

        if any(('x-package' in targets[profile_name]) for profile_name in misses):
            (selection / 'pool-required').touch()

        artifacts.write_arguments(selection / 'missing.argv', list(misses))
        write_record(operation_run / 'deployment.json', {'matched': profile_images, 'missing': misses})

        return

    if misses:
        matched_profiles = list(profile_images)
        lines = [f'Cannot select deployment images. Input checks passed for {matched_profiles=}.']

        for (profile_name, reason) in misses.items():
            affected_services = [service for (service, profile) in services.items() if profile == profile_name]

            lines.append(f'{affected_services=}. {reason}')

        deployment = read_record(inputs / 'request.json')['profile'].rsplit('/', 1)[0]

        lines.append(f'Run make build DEPLOYMENT={shlex.quote(deployment)} with the same DOCKER_CONTEXT and a complete WHEELHOUSE for packaged images.')
        report = '\n'.join(lines)
        selection_error = NoMatchingBuildError(report)

        try:
            (operation_run / 'logs/image-selection.log').write_text(report + '\n')
        except OSError as log_error:
            raise log_error from selection_error

        raise selection_error

    rendered = read_record(inputs / 'rendered.json')
    override = deployment_image_override(services, profile_images)

    write_record(inputs / 'images.override.json', override)
    references = dict.fromkeys(service['image'] for service in rendered['services'].values())

    artifacts.write_arguments(inputs / 'deployment-images.argv', list(references))

    write_record(
        selection / 'deployment.json',
        {
            'services': {
                service: {
                    'reference': rendered['services'][service]['image'],
                    'profile': profile,
                    'image': profile_images[profile],
                }
                for (service, profile) in services.items()
            }
        },
    )


def _deployment_inspection_images(operation_run: Path, output: Path, references: list[str]) -> None:
    """Translate an adapter's original references to the already admitted IDs."""
    selected_services = read_record(operation_run / 'inputs/image-selection/deployment.json')['services']
    admitted = {service['reference']: service['image'] for service in selected_services.values()}
    rendered = read_record(operation_run / 'inputs/rendered.json')
    graph_images = {service['image'] for service in rendered['services'].values()}
    resolve_image = None
    selected_images = []

    for reference in references:
        if reference in admitted:
            selected_images.append(admitted[reference])
        elif reference in admitted.values():
            selected_images.append(reference)
        elif not (reference in graph_images):
            raise ValueError(f'Cannot inspect deployment image {reference!r}: it is outside this run\'s selected service graph')
        elif reference.startswith('sha256:'):
            selected_images.append(image_identity.image_id(reference))
        else:
            if resolve_image is None:
                engine_endpoint = read_record(operation_run / 'inputs/request.json')['engine']
                resolve_image = image_identity.image_resolver(operation_run.parent.parent, engine_endpoint)

            selected_images.append(resolve_image(reference))

    artifacts.write_arguments(output, selected_images)


def _deployment_inspection_facts(operation_run: Path, output: Path, references: list[str]) -> None:
    """Bind engine observations to this operation's admitted image requests."""
    expected_images = Path(str(output) + '.argv').read_bytes().decode().split('\0')[:-1]
    requested_images = dict(zip(references, expected_images, strict=True))
    observed_images = {}

    for (observation_index, line) in enumerate(Path(str(output) + '.raw.jsonl').read_text().splitlines()):
        try:
            observation = json.loads(line)
            raw_id = observation['id']
        except (json.JSONDecodeError, KeyError, TypeError) as malformed_observation:
            raise ValueError(
                f'Cannot bind deployment images: engine {observation_index=} must be a JSON object with an image ID.'
            ) from malformed_observation

        observed_id = image_identity.image_id(raw_id)

        if (observed_id in observed_images) and (observed_images[observed_id] != observation):
            raise ValueError(f'Cannot bind deployment images: conflicting observations for {observed_id=}')

        observed_images[observed_id] = observation

    expected_ids = set(expected_images)
    observed_ids = set(observed_images)

    if observed_ids != expected_ids:
        missing_ids = sorted(expected_ids - observed_ids)
        unexpected_ids = sorted(observed_ids - expected_ids)

        raise ValueError(
            f'Cannot bind deployment images: {missing_ids=}, {unexpected_ids=}. '
            f'Check the selected Docker context and image IDs, then retry the same command.'
        )

    images_by_reference = {reference: observed_images[image_id] for (reference, image_id) in requested_images.items()}

    inputs = operation_run / 'inputs'
    rendered = read_record(inputs / 'rendered.json')
    admitted = read_record(inputs / 'image-selection/deployment.json')['services']

    for (role, selection) in admitted.items():
        reference = rendered['services'][role]['image']

        if reference in images_by_reference:
            observed_id = images_by_reference[reference]['id']
            selected_id = image_identity.image_id(selection['image'])

            if selection['reference'] != reference:
                raise ValueError(
                    f'Cannot bind deployment {role=}: captured and admitted image references differ. '
                    f'They must come from the same deployment selection before probing.'
                )

            if observed_id != selected_id:
                raise ValueError(
                    f'Cannot bind deployment {role=}: {observed_id=} differs from {selected_id=}. '
                    f'Engine observations must match the admitted role before probing.'
                )

    # Keep one user per requested ID, including repeats, in request order.
    # The engine may return observations in any order.
    artifacts.write_arguments(
        inputs / 'image-users.argv',
        [
            (observed_images[image_id].get('user') or '')
            for image_id in expected_images
        ],
    )

    write_record(output, images_by_reference)


def record_test_image(operation_run: Path) -> None:
    """Bind the observed immutable image to this test run before dispatch."""
    captured_inputs = operation_run / 'inputs'
    selected_image_id = read_image_id(captured_inputs / 'test-image.id')
    observed_image_id = image_identity.image_id(read_record(captured_inputs / 'test-image.json')['id'])

    if observed_image_id != selected_image_id:
        raise ValueError(f'Cannot admit test image: {observed_image_id=} differs from {selected_image_id=}')

    test_record = read_record(operation_run / 'tests.json')
    test_record['image'] = observed_image_id

    write_record(operation_run / 'tests.json', test_record)


def test_arguments(operation_run: Path, suite_name: str) -> None:
    """Project the selected offline Compose test service through existing grants."""
    from hub.deployment import service_probe

    captured_inputs = operation_run / 'inputs'
    rendered_test_compose = read_record(captured_inputs / 'test-compose.json')

    if suite_name not in rendered_test_compose['services']:
        raise ValueError(f'Cannot run test suite {suite_name!r}: it is absent from compose/test.yml')

    test_service = rendered_test_compose['services'][suite_name]

    if test_service.get('network_mode') != 'none':
        raise ValueError(f'Cannot run offline tests: {suite_name} must declare network_mode: none')

    if test_service.get('depends_on'):
        raise ValueError(f'Cannot run {suite_name!r} as one offline worker: it declares dependent services')

    # A build declaration does not grant worker runtime capabilities. The exact
    # image was selected from the same profile's published build record.
    test_service.pop('build', None)

    observed_image = read_record(captured_inputs / 'test-image.json')

    service_probe(
        rendered_test_compose,
        suite_name,
        observed_image,
        captured_inputs / 'test',
        None,
        test_service.get('volumes', []),
        include_devices=True,
        readonly_mounts=False,
    )


def select_test_suite(operation_run: Path, suite_name: str) -> None:
    """Scope the authored suite map before Compose expands required variables."""
    captured_inputs = operation_run / 'inputs'
    declaration = read_record(captured_inputs / 'test-declarations.json')
    declared_suites = declaration['x-test-suites']

    if not (suite_name in declared_suites):
        raise ValueError(
            f'Cannot run tests with TEST_SUITE={reprlib.repr(suite_name)}: '
            f'choose from {", ".join(sorted(declared_suites))} in compose/test.yml'
        )

    if suite_name not in declaration['services']:
        raise ValueError(f'Cannot select {suite_name!r}: services must reference x-test-suites in compose/test.yml')

    # Compose has resolved YAML aliases, but short bind mounts in the typed
    # services are ambiguous until their host paths have been interpolated.
    # Render the selected authored service through Compose for both views.
    selected = {suite_name: declared_suites[suite_name]}
    model = {key: value for key, value in declaration.items() if not key.startswith('x-')}
    model['services'] = model['x-test-suites'] = selected

    write_record(captured_inputs / 'test-suite.json', model)


def test_identity(operation_run: Path, suite_name: str) -> None:
    """Use an explicit Python bootstrap when the selected test image is not Python."""
    captured_inputs = operation_run / 'inputs'
    # Compare like-for-like Compose projections before granting any worker
    # access. The metadata map may not override a different runtime service.
    declared = read_record(captured_inputs / 'test-declarations.json')['services'][suite_name]
    selected = read_record(captured_inputs / 'test-selected.json')['services'][suite_name]

    if declared != selected:
        raise ValueError(
            f'Cannot run TEST_SUITE={suite_name!r}: services and x-test-suites differ. '
            'Use the same YAML alias for both in compose/test.yml.'
        )

    suite = read_record(captured_inputs / 'test-compose.json')['x-test-suites'][suite_name]
    identity_declaration = suite.get('x-identity')

    if identity_declaration is None:
        probe_image = (captured_inputs / 'test-image.id').read_text().strip()
        probe_interpreter = '/usr/local/bin/python'
    else:
        engine_endpoint = read_record(captured_inputs / 'request.json')['engine']
        resolve_image = image_identity.image_resolver(operation_run.parent.parent, engine_endpoint)
        probe_image = resolve_image(identity_declaration['image'])

        probe_interpreter = identity_declaration['interpreter']

        if not (isinstance(probe_interpreter, str) and PurePosixPath(probe_interpreter).is_absolute()):
            raise ValueError(f'Cannot map {suite_name} test user: declare an absolute Python identity interpreter')

    artifacts.write_arguments(captured_inputs / 'test.identity', [probe_image, probe_interpreter])


def main(phase_arguments: list[str]) -> None:
    """Dispatch the shell owner's fixed phases with explicit argument shapes."""

    match phase_arguments:
        case ['hub-source', repository_directory, operation_directory]:
            capture_hub(repository_root=Path(repository_directory), operation_run=Path(operation_directory))
        case ['test-source', repository_directory, operation_directory]:
            capture_tests(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory),
            )
        case ['test-selection', repository_directory, operation_directory, profile_name]:
            select_test_image(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory),
                profile_name=profile_name,
            )
        case ['test-image', operation_directory]:
            record_test_image(Path(operation_directory))
        case ['test-suite', operation_directory, suite_name]:
            select_test_suite(Path(operation_directory), suite_name)
        case ['test-identity', operation_directory, suite_name]:
            test_identity(Path(operation_directory), suite_name)
        case ['test-arguments', operation_directory, suite_name]:
            test_arguments(Path(operation_directory), suite_name)
        case ['source', repository_directory, operation_directory, *source_selectors]:
            operation_run = Path(operation_directory)

            if source_selectors:
                source_inventory = materialize_git(
                    repository_root=Path(repository_directory),
                    source_revision=read_record(operation_run / 'inputs/request.json')['revision'],
                    capture_directory=operation_run / 'inputs/repository',
                    source_selectors=sorted(set([*source_selectors, 'hub/release.json'])),
                )

                write_record(operation_run / 'inputs/source.json', {'files': source_inventory})
            else:
                source_digest = materialize_checkout(
                    repository_root=Path(repository_directory),
                    capture_directory=operation_run / 'inputs/repository',
                )

                write_record(operation_run / 'inputs/source.json', {'sha256': source_digest})

            capture_hub(repository_root=operation_run / 'inputs/repository', operation_run=operation_run)
        case [
            'snapshot',
            repository_directory,
            operation_directory,
            source_operation,
            source_profile,
            engine_endpoint,
            source_subdirectory,
            destination_subdirectory,
            *member_names,
        ]:
            snapshot_output(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory),
                source_operation=source_operation,
                source_profile=source_profile,
                engine_endpoint=engine_endpoint,
                source_subdirectory=source_subdirectory,
                destination_subdirectory=destination_subdirectory,
                member_names=member_names,
            )
        case [
            'snapshot-run',
            repository_directory,
            operation_directory,
            selected_name,
            source_operation,
            source_profile,
            engine_endpoint,
            retirement_receipt,
            source_subdirectory,
            destination_subdirectory,
            *member_names,
        ]:
            snapshot_named_output(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory),
                selected_name=selected_name,
                source_operation=source_operation,
                source_profile=source_profile,
                engine_endpoint=engine_endpoint,
                retirement_receipt=retirement_receipt,
                source_subdirectory=source_subdirectory,
                destination_subdirectory=destination_subdirectory,
                member_names=member_names,
            )
        case ['profiles']:
            for (profile_name, service_declaration) in json.load(sys.stdin)['x-build-targets'].items():
                if ('x-package' in service_declaration) or ('build' in service_declaration):
                    sys.stdout.write(profile_name + '\n')
        case ['package-required', profile_name]:
            print('true' if 'x-package' in json.load(sys.stdin)['x-build-targets'][profile_name] else 'false')
        case ['test-pool-required', profile_name]:
            selected_service = json.load(sys.stdin)['x-build-targets'][profile_name]

            print('true' if _builds_test_environment(selected_service) else 'false')
        case ['image-sources', declaration_filename]:
            # The native owner disconnects stdin; read the exact retained
            # declaration instead of relying on an inherited input stream.
            declared_images = set()

            for service_declaration in read_record(Path(declaration_filename))['x-build-targets'].values():
                package_intent = service_declaration.get('x-package', {})

                declared_images.update(
                    package_intent[image_role]
                    for image_role in ('base', 'resolver')
                    if image_role in package_intent
                )

                if ('build' not in service_declaration) and ('image' in service_declaration):
                    declared_images.add(service_declaration['image'])

                for build_context in service_declaration.get('build', {}).get('additional_contexts', {}).values():
                    if build_context.startswith('docker-image://'):
                        declared_images.add(build_context.removeprefix('docker-image://'))

            print(
                *(
                    image_identity.immutable_image(image_reference)
                    for image_reference in sorted(declared_images)
                ),
                sep='\n',
            )
        case ['acquired-image', repository_directory, engine_endpoint, image_reference]:
            print(image_identity.image_resolver(Path(repository_directory), engine_endpoint)(image_reference))
        case ['selected-image', repository_directory, profile_name, engine_endpoint]:
            print(selected_build_image(Path(repository_directory), profile_name, engine_endpoint))
        case ['image-profile', operation_directory, profile_name]:
            operation_run = Path(operation_directory)
            selected_service = read_record(operation_run / 'inputs/images.json')['x-build-targets'][profile_name]
            profile_directory = _selection_directory(operation_run, profile_name)

            artifacts.write_arguments(
                profile_directory / 'profiles.argv',
                [profile_name] if 'build' in selected_service else []
            )
        case ['current-image', repository_directory, operation_directory, profile_name, engine_endpoint]:
            print(
                current_build_image(
                    Path(repository_directory),
                    profile_name,
                    engine_endpoint,
                    selection_run=Path(operation_directory),
                )
            )
        case ['deployment-profiles', operation_directory]:
            _deployment_selection_profiles(Path(operation_directory))
        case ['deployment-image-override', operation_directory]:
            _deployment_selection_override(Path(operation_directory))
        case ['deployment-image-override', operation_directory, '--build']:
            _deployment_selection_override(Path(operation_directory), plan_build=True)
        case ['deployment-inspection-images', operation_directory, output_path, *references]:
            _deployment_inspection_images(Path(operation_directory), Path(output_path), references)
        case ['deployment-inspection-facts', operation_directory, output_path, *references]:
            _deployment_inspection_facts(Path(operation_directory), Path(output_path), references)
        case ['build-aliases', operation_directory, plan_filename, profile_name]:
            prepare_build_aliases(Path(operation_directory), plan_filename, profile_name)
        case ['declaration', repository_directory, operation_directory, package_action]:
            capture_declaration(
                repository_root=Path(repository_directory),
                run_directory=Path(operation_directory),
                package_action=package_action,
            )
        case ['capture', repository_directory, operation_directory, wheel_directory, package_action, *selection_arguments]:
            repository_root = Path(repository_directory)
            operation_run = Path(operation_directory)

            capture_hub(repository_root=repository_root, operation_run=operation_run)

            complete_environment.capture_package(
                repository_root=repository_root,
                operation_run=operation_run,
                wheel_pool=Path(wheel_directory),
                package_action=package_action,
                selection_arguments=selection_arguments,
            )
        case ['arguments', operation_directory, package_action, *upgrade_packages]:
            complete_environment.package_arguments(Path(operation_directory), package_action, upgrade_packages)
        case ['resolved', operation_directory]:
            complete_environment.resolved_lock(Path(operation_directory))
        case ['stage-choices', repository_directory, operation_directory]:
            sys.stdout.writelines(
                (run_name + '\n')
                for run_name in complete_environment.reviewed_lock_choices(
                    repository_root=Path(repository_directory),
                    operation_run=Path(operation_directory)
                )
            )
        case ['apply', repository_directory, operation_directory, *reviewed_selection]:
            if not (len(reviewed_selection) <= 1):
                raise ValueError(f'Cannot apply a lock: expected at most one reviewed run, received {len(reviewed_selection)}')

            selected_run = reviewed_selection[0] if reviewed_selection else None

            complete_environment.apply_lock(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory),
                selected_run=selected_run,
            )
        case ['resolver', operation_directory]:
            environment_plan(Path(operation_directory), 'resolver', resolver=True)
        case ['environment', operation_directory, profile_name]:
            environment_plan(Path(operation_directory), profile_name)
        case ['application-result', repository_directory, operation_directory]:
            complete_environment.observe_lock_application(
                repository_root=Path(repository_directory),
                operation_run=Path(operation_directory)
            )
        case ['contexts', repository_directory, operation_directory, profile_name]:
            capture_contexts(
                repository_root=Path(repository_directory),
                run_directory=Path(operation_directory),
                profile_name=profile_name,
            )
        case ['export', repository_directory, operation_directory, wheel_directory]:
            complete_environment.install_wheels(
                repository_root=Path(repository_directory),
                run_directory=Path(operation_directory),
                wheel_pool=Path(wheel_directory),
            )
        case ['os-lock']:
            debian.resolve(Path('/stage'), Path('/scratch/os-packages.lock'))
        case ['tool-download']:
            public_release.download_missing(
                read_record(Path('/stage/tool.json')),
                artifact_pool=Path('/pool'),
                worker_scratch=Path('/scratch'),
            )
        case ['tool-publish', operation_directory]:
            captured_inputs = Path(operation_directory) / 'inputs'

            public_release.publish_download(
                read_record(captured_inputs / 'tool.json'),
                artifact_pool=Path(read_record(captured_inputs / 'request.json')['wheelhouse']),
                worker_scratch=captured_inputs / 'scratch',
            )
        case ['os-download']:
            debian.download(Path('/stage'), Path('/scratch'))
        case ['os-publish', operation_directory]:
            debian.publish(Path(operation_directory) / 'inputs')
        case [('os-capture' | 'os-check' | 'os-missing') as action, operation_directory]:
            debian.cached(Path(operation_directory) / 'inputs', acquire=action == 'os-missing', capture=action == 'os-capture')
        case ['failed-build-refs', operation_directory, profile_name, *prior_native_groups]:
            (native_group_ref, native_ref_ids) = failed_build_refs(
                Path(operation_directory),
                profile_name,
                prior_native_groups
            )

            sys.stdout.buffer.write(b''.join((value.encode() + b'\0') for value in (native_group_ref, *native_ref_ids)))
        case ['settle-failed-build', operation_directory, profile_name, *prior_native_groups]:
            settle_failed_build(Path(operation_directory), profile_name, prior_native_groups)
        case ['identity', operation_directory, bake_target_name, metadata_filename]:
            captured_inputs = Path(operation_directory) / 'inputs'
            build_metadata = json.loads(read_regular_file(captured_inputs / 'scratch' / metadata_filename)[0])
            image_identifier = image_identity.image_id(build_metadata[bake_target_name]['containerimage.digest'])

            (captured_inputs / 'candidate.id').write_text(image_identifier + '\n')
        case ['admit', operation_directory, profile_name]:
            captured_inputs = Path(operation_directory) / 'inputs'
            image_identifier = read_image_id(captured_inputs / 'image-observed')

            image_tags = read_record(captured_inputs / 'build-execution.json')['target'][profile_name].get('tags', [])

            if not (
                isinstance(image_tags, list) and
                all(
                    (isinstance(image_tag, str) and image_tag)
                    for image_tag in image_tags
                )
            ):
                raise ValueError('Cannot publish image output: target tags must be nonempty strings')

            # Classic Docker reports the config ID from inspect, while the
            # native build digest names the manifest used by RepoDigests.
            image_digests = created_digest_aliases(
                captured_inputs,
                read_image_id(captured_inputs / 'candidate.id'),
                image_tags
            )

            # An admitted image needs an owner even if publication is interrupted.
            # Only a completed build makes the image eligible for selection.
            with run_lock(Path(operation_directory).parent.parent):
                operation_request = read_record(captured_inputs / 'request.json')
                temporary_images = operation_request.setdefault('temporary_images', [])

                if not isinstance(temporary_images, list):
                    raise ValueError('Cannot admit a temporary image: request temporary_images must be a list')

                temporary_images.extend(
                    {'id': image_identifier, 'tag': image_tag, 'digests': image_digests}
                    for image_tag in (image_tags or [None])
                )

                write_record(captured_inputs / 'request.json', operation_request)

            (captured_inputs / 'image.id').write_text(image_identifier + '\n')
            write_record(captured_inputs / 'image-tags.json', image_tags)
            write_record(captured_inputs / 'image-digests.json', image_digests)
        case _:
            raise ValueError(f'Cannot run package/build phase: unexpected arguments {phase_arguments!r}')


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except NoMatchingBuildError as missing_build:
        raise SystemExit(str(missing_build)) from missing_build
