"""Decide which recorded images may be removed.

Python compares build records with Docker's image metadata. It preserves current
images and images with unknown ownership, extra tags or published digest names.
The companion shell obtains that metadata, checks for containers still using
each candidate, and asks Docker to remove its exact ID without force. Keeping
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
from hub.work import read_record, require_settled_engine_runs, run_lock, run_snapshot, write_record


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

        image_labels = inspected_image['Labels']

        if not (
            (image_labels is None) or
            (
                isinstance(image_labels, dict) and
                all(
                    (isinstance(label_name, str) and isinstance(label_text, str))
                    for (label_name, label_text) in image_labels.items()
                )
            )
        ):
            raise ValueError('Cannot retire images: malformed labels in engine inspection')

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

        for (run_directory, run_request, output_facts, completed_at) in retained_runs.values():
            if (run_request['engine'] != engine_endpoint) or (run_directory == retirement_run):
                continue

            if (
                (output_facts is None) or
                (run_request['operation'] != 'build') or
                (output_facts['outcome'] != 'success') or
                (output_facts.get('images_retired') is True)
            ):
                continue

            output_ids = set()

            for image_output in output_facts['images']:
                image_id = image_identity(image_output['id'])

                output_ids.add(image_id)
                recorded_tags = image_ownership.setdefault(image_id, [])

                if image_output['tag'] is not None:
                    if not isinstance(image_output['tag'], str):
                        raise ValueError('Cannot retire images: a build output tag must be text or null')

                    recorded_tags.append(image_output['tag'])

            profile_name = run_request['profile']
            build_selection = (completed_at, run_directory.name, output_ids)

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
            image_identity(image_output['id'])
            for dependency_name in borrowed_runs
            if (retained_runs[dependency_name].output_facts or {}).get('images_retired') is not True
            for image_output in (retained_runs[dependency_name].output_facts or {}).get('images', [])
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
    """Mark successful build records whose every exact output is absent."""

    present_image_ids = set(engine_image_ids(image_listing))
    marked_runs = []

    with run_lock(repository_root) as run_parent:
        (retained_runs, _protected_runs) = run_snapshot(run_parent)

        for (run_directory, run_request, output_facts, _completed_at) in retained_runs.values():
            if not (
                (run_request['operation'] == 'build') and
                (run_request['engine'] == engine_endpoint) and
                (output_facts is not None) and
                (output_facts['outcome'] == 'success') and
                (output_facts.get('images_retired') is not True)
            ):
                continue

            image_outputs = output_facts.get('images')

            if not (isinstance(image_outputs, list) and image_outputs):
                raise ValueError(f'Cannot mark build {run_directory.name}: its successful output has no image IDs')

            image_ids = {image_identity(image_output['id']) for image_output in image_outputs}

            if image_ids.isdisjoint(present_image_ids):
                output_path = run_directory / run_request['output']

                write_record(output_path, output_facts | {'images_retired': True})
                marked_runs.append(run_directory.name)

    return marked_runs


def owned_image_ids(image_listing: str, image_ownership: dict[str, Any]) -> list[str]:
    """Inspect only recorded outputs that are still present on this engine."""

    return [image_id for image_id in engine_image_ids(image_listing) if image_id in image_ownership['owned']]


def select_images(inspected_images: list[dict[str, Any]], image_ownership: dict[str, Any]) -> list[str]:
    """Retire only exact owned outputs whose remaining aliases are also owned."""
    protected_images = {image_identity(image_id) for image_id in image_ownership['protected']}
    obsolete_images = []

    for inspected_image in inspected_images:
        image_id = inspected_image['Id']

        if (
            (image_id not in image_ownership['owned']) or
            (image_id in protected_images) or
            (inspected_image['RepoDigests'])
        ):
            continue

        # Docker refuses removal by ID while several tags still name it. Never
        # force removal or turn this lane into a second tag-management owner.
        if len(inspected_image['RepoTags'] or []) > 1:
            continue

        known_tags = image_ownership['owned'][image_id]

        if not (isinstance(known_tags, list) and all(isinstance(image_tag, str) for image_tag in known_tags)):
            raise ValueError('Cannot retire images: ownership must declare its exact original tags')

        if all((image_tag in known_tags) for image_tag in (inspected_image['RepoTags'] or [])):
            obsolete_images.append(image_id)

    return list(dict.fromkeys(obsolete_images))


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
            present_owned_images = owned_image_ids(
                (captured_inputs / 'image-ids').read_text(),
                read_record(captured_inputs / 'ownership.json'),
            )

            sys.stdout.writelines((image_id + '\n') for image_id in present_owned_images)
        case 'select':
            (inspection_path,) = command_options.arguments
            inspected_images = metadata(Path(inspection_path).read_text())

            sys.stdout.writelines(
                (image_id + '\n')
                for image_id in select_images(inspected_images, read_record(captured_inputs / 'ownership.json'))
            )
        case 'absent':
            (image_id,) = command_options.arguments
            image_id = image_identity(image_id)
            image_is_absent = (image_id not in engine_image_ids((captured_inputs / 'removal-image-ids').read_text()))

            if not image_is_absent:
                raise ValueError(f'Cannot confirm removal of {image_id}: the engine still lists the image')
        case 'mark-retired':
            (repository_directory, engine_endpoint, inventory_filename) = command_options.arguments

            marked_runs = mark_retired_outputs(
                repository_root=Path(repository_directory),
                engine_endpoint=engine_endpoint,
                image_listing=Path(inventory_filename).read_text(),
            )

            sys.stdout.writelines((run_name + '\n') for run_name in marked_runs)
        case 'removed':
            (image_id,) = command_options.arguments
            result_path = command_options.run / 'retirement.json'
            output_facts = read_record(result_path) if result_path.exists() else {'removed': []}

            output_facts['removed'].append(image_identity(image_id))
            write_record(result_path, output_facts)
        case _:
            argument_parser.error(
                f'Unknown image-retirement phase {reprlib.repr(command_options.phase)}; use its owning Make command'
            )


if __name__ == '__main__':
    main()
