"""Decide which recorded images may be removed.

Python compares build records with Docker's image metadata. It preserves current
images and foreign references while releasing obsolete producer-owned claims.
The companion shell obtains that metadata, checks for containers still using
each candidate, and asks Docker to remove owned references without force. Keeping
commands there lets the existing shell owner handle interruption and cleanup.
"""

import argparse
import json
import re
import reprlib
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub.image_identity import is_build_repository

from hub.work import (
    read_record,
    require_settled_engine_runs,
    run_lock,
    run_snapshot,
    unretired_image_facts,
    write_record,
)


def image_identity(image_reference: object) -> str:
    """Admit an immutable image identifier from a persisted or engine boundary."""

    if not (isinstance(image_reference, str) and (re.fullmatch(r'sha256:[0-9a-f]{64}', image_reference) is not None)):
        raise ValueError(f'Cannot retire images: expected a full immutable image ID, received {reprlib.repr(image_reference)}')

    return image_reference


def metadata(inspection_output: str) -> list[dict[str, Any]]:
    """Admit only the fields used for deletion; never capture environment values."""

    inspected_images = [
        json.loads(inspection_line)
        for inspection_line in inspection_output.splitlines()
        if inspection_line
    ]

    for inspected_image in inspected_images:
        image_identity(inspected_image['Id'])

        for alias_field in ('RepoTags', 'RepoDigests'):
            image_aliases = inspected_image[alias_field]

            if not (
                (image_aliases is None) or
                (
                    isinstance(image_aliases, list) and
                    all(
                        isinstance(image_alias, str)
                        for image_alias in image_aliases
                    )
                )
            ):
                raise ValueError(f'Cannot retire images: malformed {alias_field} in engine inspection')

    return inspected_images


def owned_outputs(
    *,
    repository_root: Path,
    engine_endpoint: str,
    retirement_run: Path,
    declared_profiles: set[str]
) -> dict[str, Any]:
    """Use published build records; preserve current selections and live borrows."""
    image_ownership: dict[str, list[str]] = {}
    latest_builds: dict[str, tuple[datetime, str, set[str]]] = {}

    with run_lock(repository_root) as run_parent:
        (retained_runs, protected_runs) = run_snapshot(run_parent)

        for retained_run in retained_runs.values():
            run_directory = retained_run.run_directory
            run_request = retained_run.request_facts
            output_facts = retained_run.output_facts

            if (run_request['engine'] != engine_endpoint) or (run_directory == retirement_run):
                continue

            image_facts = unretired_image_facts(retained_run)

            if not image_facts:
                continue

            output_ids = set()

            for (_fact_engine, image_id, image_tag) in image_facts:
                output_ids.add(image_id)
                recorded_tags = image_ownership.setdefault(image_id, [])

                if image_tag is not None:
                    recorded_tags.append(image_tag)

            if not (
                (run_request['operation'] == 'build') and
                (output_facts is not None) and
                (output_facts['outcome'] == 'success')
            ):
                continue

            profile_name = run_request['profile']
            build_selection = (*retained_run.completion_order, output_ids)

            if (
                (profile_name in declared_profiles) and
                (
                    (profile_name not in latest_builds) or (build_selection[:2] > latest_builds[profile_name][:2])
                )
            ):
                latest_builds[profile_name] = build_selection

        # A dependency edge is a real borrow; mere historical retention is not.
        borrowed_runs = {
            dependency_name
            for run_name in protected_runs
            for dependency_name in retained_runs[run_name].request_facts['dependencies']
        }

        borrowed_images = {
            image_id
            for dependency_name in borrowed_runs
            for (fact_engine, image_id, _image_tag) in unretired_image_facts(retained_runs[dependency_name])
            if fact_engine == engine_endpoint
        }

    protected_images = borrowed_images | {
        image_id
        for (_, _, current_image_ids) in latest_builds.values()
        for image_id in current_image_ids
    }

    return {'owned': image_ownership, 'protected': sorted(protected_images)}


def engine_image_ids(image_listing: str) -> list[str]:
    """Admit and deduplicate the engine's complete immutable-ID listing."""

    return list(dict.fromkeys(image_identity(image_id) for image_id in image_listing.splitlines()))


def mark_retired_outputs(
    *,
    repository_root: Path,
    engine_endpoint: str,
    image_listing: str,
) -> list[str]:
    """Mark image-owning runs whose every exact output is absent."""

    present_image_ids = set(engine_image_ids(image_listing))
    marked_runs = []

    with run_lock(repository_root) as run_parent:
        (retained_runs, _protected_runs) = run_snapshot(run_parent)

        for retained_run in retained_runs.values():
            run_directory = retained_run.run_directory
            run_request = retained_run.request_facts
            output_facts = retained_run.output_facts

            if not (
                (run_request['engine'] == engine_endpoint) and
                (output_facts is not None) and
                (output_facts.get('images_retired') is not True)
            ):
                continue

            image_ids = {image_id for (_fact_engine, image_id, _image_tag) in unretired_image_facts(retained_run)}

            if not image_ids:
                continue

            if image_ids.isdisjoint(present_image_ids):
                output_path = run_directory / run_request['output']

                write_record(output_path, output_facts | {'images_retired': True})
                marked_runs.append(run_directory.name)

    return marked_runs


def retirement_image_ids(image_listing: str, image_ownership: dict[str, Any]) -> list[str]:
    """Inspect present owned outputs only when they are eligible for retirement."""

    protected_images = {image_identity(image_id) for image_id in image_ownership['protected']}

    return [
        image_id
        for image_id in engine_image_ids(image_listing)
        if (image_id in image_ownership['owned']) and (image_id not in protected_images)
    ]


def select_images(inspected_images: list[dict[str, Any]], image_ownership: dict[str, Any]) -> list[str]:
    """Retire only exact owned outputs whose remaining aliases are also owned."""
    protected_images = {image_identity(image_id) for image_id in image_ownership['protected']}
    obsolete_images = []

    for inspected_image in inspected_images:
        image_id = inspected_image['Id']

        if (image_id not in image_ownership['owned']) or (image_id in protected_images):
            continue

        # Docker refuses removal by ID while several tags still name it. Never
        # force removal or turn this lane into a second tag-management owner.
        if len(inspected_image['RepoTags'] or []) > 1:
            continue

        known_aliases = image_ownership['owned'][image_id]

        if not (isinstance(known_aliases, list) and all(isinstance(image_alias, str) for image_alias in known_aliases)):
            raise ValueError('Cannot retire images: ownership must declare its exact original aliases')

        observed_aliases = (inspected_image['RepoTags'] or []) + (inspected_image['RepoDigests'] or [])

        if all((image_alias in known_aliases) for image_alias in observed_aliases):
            obsolete_images.append(image_id)

    return list(dict.fromkeys(obsolete_images))


def reference_repository(reference: str) -> str:
    """Group tag and digest names affected together by Docker untagging."""
    repository = reference.split('@', 1)[0]

    if ':' in repository.rsplit('/', 1)[-1]:
        repository = repository.rsplit(':', 1)[0]

    return repository


def removal_targets(inspected_images: list[dict[str, Any]], image_ownership: dict[str, Any]) -> list[tuple[str, str]]:
    """Release owned references while foreign repositories retain shared bytes.

    Docker may remove digest references alongside a tag, or all repository tags
    alongside a digest. Every observed reference in that repository must belong
    to this producer before any member can be removed.
    """
    removable_images = set(select_images(inspected_images, image_ownership))
    targets = []

    for inspected_image in inspected_images:
        image_id = inspected_image['Id']

        if image_id in removable_images:
            targets.append((image_id, image_id))

        if (image_id not in image_ownership['owned']) or (image_id in image_ownership['protected']):
            continue

        known_aliases = set(image_ownership['owned'][image_id])
        observed_aliases = (inspected_image['RepoTags'] or []) + (inspected_image['RepoDigests'] or [])
        blocked_repositories = {reference_repository(alias) for alias in observed_aliases if alias not in known_aliases}

        targets.extend(
            (image_id, alias)
            for alias in observed_aliases
            if
            (alias in known_aliases) and
            (reference_repository(alias) not in blocked_repositories) and
            (
                is_build_repository(reference_repository(alias)) or
                ((not blocked_repositories) and (alias in (inspected_image['RepoDigests'] or [])))
            )
        )

    return list(dict.fromkeys(targets))


def main() -> None:
    """Project owned images and admit observed removals for the shell owner."""
    argument_parser = argparse.ArgumentParser(description=__doc__)

    argument_parser.add_argument('phase')
    argument_parser.add_argument('run', type=Path)
    argument_parser.add_argument('arguments', nargs='*')
    command_options = argument_parser.parse_args()
    captured_inputs = command_options.run / 'inputs'

    match command_options.phase:
        case 'guard':
            (repository_directory, engine_endpoint) = command_options.arguments

            require_settled_engine_runs(Path(repository_directory), engine_endpoint, retirement_run=command_options.run)
        case 'facts':
            (repository_root, engine_endpoint) = command_options.arguments
            image_declaration = read_record(captured_inputs / 'declaration.json')

            image_ownership = owned_outputs(
                repository_root=Path(repository_root),
                engine_endpoint=engine_endpoint,
                retirement_run=command_options.run,
                declared_profiles=set(image_declaration['services']),
            )

            sys.stdout.write(json.dumps(image_ownership) + '\n')
        case 'inventory':
            present_owned_images = retirement_image_ids(
                (captured_inputs / 'image-ids').read_text(),
                read_record(captured_inputs / 'ownership.json'),
            )

            sys.stdout.writelines((image_id + '\n') for image_id in present_owned_images)
        case 'select' | 'eligible':
            (inspection_path,) = command_options.arguments
            inspected_images = metadata(Path(inspection_path).read_text())

            selected_targets = removal_targets(inspected_images, read_record(captured_inputs / 'ownership.json'))

            if command_options.phase == 'select':
                whole_images = {image_id for (image_id, reference) in selected_targets if image_id == reference}

                selected_targets = [
                    (image_id, reference)
                    for (image_id, reference) in selected_targets
                    if (image_id == reference) or (image_id not in whole_images)
                ]

                # Recheck the ID after releasing its private aliases. A single
                # remaining public tag can then use the original ID-only lane.
                selected_targets = list(
                    dict.fromkeys(
                        [
                            *selected_targets,
                            *(
                                (image_id, image_id)
                                for (image_id, _reference) in selected_targets
                            ),
                        ]
                    )
                )

            sys.stdout.buffer.write(
                b''.join(
                    (value.encode() + b'\0')
                    for target in selected_targets
                    for value in target
                )
            )
        case 'absent':
            (image_id, *references) = command_options.arguments
            image_id = image_identity(image_id)
            image_is_absent = (image_id not in engine_image_ids((captured_inputs / 'absence-image-ids').read_text()))

            if not image_is_absent:
                reference = references[0] if references else image_id

                if reference != image_id:
                    (observed_image,) = metadata((captured_inputs / 'after-removal.jsonl').read_text())
                    observed_aliases = (observed_image['RepoTags'] or []) + (observed_image['RepoDigests'] or [])

                    if (observed_image['Id'] == image_id) and (reference not in observed_aliases):
                        return

                raise ValueError(f'Cannot confirm removal of {reference=}: it remains bound to {image_id=}')
        case 'mark-retired':
            (repository_directory, engine_endpoint, inventory_filename) = command_options.arguments

            marked_runs = mark_retired_outputs(
                repository_root=Path(repository_directory),
                engine_endpoint=engine_endpoint,
                image_listing=Path(inventory_filename).read_text(),
            )

            sys.stdout.writelines((run_name + '\n') for run_name in marked_runs)
        case 'removed':
            (reference,) = command_options.arguments
            result_path = command_options.run / 'retirement.json'
            output_facts = read_record(result_path) if result_path.exists() else {'removed': []}

            output_facts['removed'].append(reference)
            write_record(result_path, output_facts)
        case _:
            argument_parser.error(
                f'Unknown image-retirement phase {reprlib.repr(command_options.phase)}; use its owning Make command'
            )


if __name__ == '__main__':
    main()
