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
from typing import Any, TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub.image_identity import is_build_repository

from hub.work import (
    RetainedRun,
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

            if image_aliases is None:
                inspected_image[alias_field] = []
            elif not (
                isinstance(image_aliases, list) and
                all(
                    isinstance(image_alias, str)
                    for image_alias in image_aliases
                )
            ):
                raise ValueError(f'Cannot retire images: malformed {alias_field} in engine inspection')

    return inspected_images


class ImageClaim(TypedDict):
    """One run can own several images. Only their joint absence retires it."""

    aliases_by_id: dict[str, list[str]]
    borrowed: bool
    current_profile: str | None


def image_claims(
    retained_runs: dict[str, RetainedRun],
    protected_runs: set[str],
    engine_endpoint: str,
) -> list[ImageClaim]:
    """Collect aliases by run and identify the newest unretired build of each profile."""

    borrowed_runs = {
        dependency_name
        for run_name in protected_runs
        for dependency_name in retained_runs[run_name].request_facts['dependencies']
    }

    output_claims: list[ImageClaim] = []
    current_profiles = set()

    published_runs = (
        retained_run
        for retained_run in retained_runs.values()
        if (retained_run.output_facts is not None) and (retained_run.request_facts['engine'] == engine_endpoint)
    )

    for retained_run in sorted(published_runs, key=lambda retained_run: retained_run.completion_order, reverse=True):
        aliases_by_id: dict[str, list[str]] = {}

        for (_, image_id, image_tag) in unretired_image_facts(retained_run):
            image_aliases = aliases_by_id.setdefault(image_id, [])

            if image_tag is not None:
                image_aliases.append(image_tag)

        if not aliases_by_id:
            continue

        current_profile = None
        profile_name = retained_run.request_facts['profile']

        if (
            (profile_name not in current_profiles) and
            retained_run.successful_for(operation_name='build', engine_endpoint=engine_endpoint, profile_name=profile_name)
        ):
            current_profiles.add(profile_name)
            current_profile = profile_name

        output_claims.append({'aliases_by_id': aliases_by_id, 'borrowed': retained_run.run_directory.name in borrowed_runs, 'current_profile': current_profile})

    return output_claims


def checked_aliases(image_id: str, image_aliases: object) -> list[str]:
    """Only explicit alias lists can grant removal authority."""

    if not (isinstance(image_aliases, list) and all(isinstance(image_alias, str) for image_alias in image_aliases)):
        raise ValueError(f'Cannot retire {image_id}: ownership must list its exact original aliases')

    return image_aliases


def retirement_inventory(image_listing: str, output_claims: list[ImageClaim], declared_profiles: set[str]) -> dict[str, list[str]]:
    """Only present owned images without a current selection or borrow can be retired."""

    protected_images = {
        image_identity(image_id)
        for output_claim in output_claims
        if output_claim['borrowed'] or (output_claim['current_profile'] in declared_profiles)
        for image_id in output_claim['aliases_by_id']
    }

    owned_aliases: dict[str, list[str]] = {}

    for output_claim in output_claims:
        for (image_id, image_aliases) in output_claim['aliases_by_id'].items():
            owned_aliases.setdefault(image_id, []).extend(checked_aliases(image_id, image_aliases))

    return {
        image_id: owned_aliases[image_id]
        for image_id in engine_image_ids(image_listing)
        if (image_id in owned_aliases) and (image_id not in protected_images)
    }


def engine_image_ids(image_listing: str) -> list[str]:
    """Admit and deduplicate the engine's complete immutable-ID listing."""

    return list(dict.fromkeys(image_identity(image_id) for image_id in image_listing.splitlines()))


def mark_retired_outputs(
    *,
    repository_root: Path,
    engine_endpoint: str,
    image_listing: str,
    output_claims: list[ImageClaim],
) -> list[str]:
    """Mark image-owning runs whose every exact output is absent."""

    present_image_ids = set(engine_image_ids(image_listing))

    # Only a whole run can retire. Reopen live records under lock before any write.
    if all(not present_image_ids.isdisjoint(output_claim['aliases_by_id']) for output_claim in output_claims):
        return []

    marked_runs = []

    with run_lock(repository_root) as run_parent:
        (retained_runs, _protected_runs) = run_snapshot(run_parent)

        for retained_run in retained_runs.values():
            run_directory = retained_run.run_directory
            run_request = retained_run.request_facts
            output_facts = retained_run.output_facts

            if (run_request['engine'] != engine_endpoint) or (output_facts is None):
                continue

            image_ids = {image_id for (_fact_engine, image_id, _image_tag) in unretired_image_facts(retained_run)}

            if image_ids and image_ids.isdisjoint(present_image_ids):
                output_path = run_directory / run_request['output']

                write_record(output_path, output_facts | {'images_retired': True})
                marked_runs.append(run_directory.name)

    return marked_runs


def reference_repository(reference: str) -> str:
    """Group tag and digest names affected together by Docker untagging."""
    repository = reference.split('@', 1)[0]

    if ':' in repository.rsplit('/', 1)[-1]:
        repository = repository.rsplit(':', 1)[0]

    return repository


def removal_targets(inspected_images: list[dict[str, Any]], eligible_aliases: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Release owned references while foreign repositories retain shared bytes.

    Docker may remove digest references alongside a tag, or all repository tags
    alongside a digest. Every observed reference in that repository must belong
    to this producer before any member can be removed.
    """
    removal_candidates = []

    for inspected_image in inspected_images:
        image_id = inspected_image['Id']

        if image_id not in eligible_aliases:
            continue

        known_aliases = set(checked_aliases(image_id, eligible_aliases[image_id]))
        observed_aliases = inspected_image['RepoTags'] + inspected_image['RepoDigests']
        blocked_repositories = {reference_repository(image_alias) for image_alias in observed_aliases if image_alias not in known_aliases}

        # Docker refuses whole-image removal by ID while multiple tags remain.
        if (len(inspected_image['RepoTags']) <= 1) and (not blocked_repositories):
            removal_candidates.append((image_id, image_id))

        removal_candidates.extend(
            (image_id, image_alias)
            for image_alias in observed_aliases
            if
            (image_alias in known_aliases) and
            (reference_repository(image_alias) not in blocked_repositories) and
            (
                is_build_repository(reference_repository(image_alias)) or
                ((not blocked_repositories) and (image_alias in inspected_image['RepoDigests']))
            )
        )

    return list(dict.fromkeys(removal_candidates))


def confirmed_disappearances(captured_inputs: Path, image_id: str, removed_reference: str | None = None) -> list[str]:
    """Confirm the requested absence and cancel stale work for all missing IDs."""
    image_id = image_identity(image_id)
    present_ids = set(engine_image_ids((captured_inputs / 'absence-image-ids').read_text()))

    if image_id in present_ids:
        if (removed_reference is None) or (removed_reference == image_id):
            raise ValueError(f'Cannot confirm removal of {image_id=}: it is still present')

        (observed_image,) = metadata((captured_inputs / 'after-removal.jsonl').read_text())
        observed_id = observed_image['Id']

        if not (observed_id == image_id):
            raise ValueError(f'Cannot confirm removal of {removed_reference=}: {observed_id=} should match {image_id=}')

        observed_aliases = observed_image['RepoTags'] + observed_image['RepoDigests']

        if removed_reference in observed_aliases:
            raise ValueError(f'Cannot confirm removal of {removed_reference=}: it remains bound to {image_id=}')

    return [
        planned_id
        for planned_id in engine_image_ids((captured_inputs / 'owned-image-ids').read_text())
        if planned_id not in present_ids
    ]


def removal_plan(eligible_targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Prefer whole images. Recheck each other ID once after releasing its private aliases."""
    whole_images = {image_id for (image_id, image_reference) in eligible_targets if image_id == image_reference}

    first_pass = [
        (image_id, image_reference)
        for (image_id, image_reference) in eligible_targets
        if (image_id == image_reference) or (image_id not in whole_images)
    ]

    recheck_ids = dict.fromkeys(image_id for (image_id, _) in first_pass if image_id not in whole_images)

    return first_pass + [(image_id, image_id) for image_id in recheck_ids]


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
            settled_runs = require_settled_engine_runs(Path(repository_directory), engine_endpoint, retirement_run=command_options.run)
            output_claims = image_claims(*settled_runs, engine_endpoint)

            if output_claims:
                write_record(captured_inputs / 'claims.json', output_claims)
        case 'inventory':
            eligible_aliases = retirement_inventory(
                (captured_inputs / 'image-ids').read_text(),
                read_record(captured_inputs / 'claims.json'),
                set(read_record(captured_inputs / 'declaration.json')['services']),
            )

            write_record(captured_inputs / 'ownership.json', eligible_aliases)
            sys.stdout.writelines((image_id + '\n') for image_id in eligible_aliases)
        case 'eligible':
            (inspection_path, image_id, image_reference) = command_options.arguments
            inspected_images = metadata(Path(inspection_path).read_text())

            if not (len(inspected_images) == 1):
                raise ValueError(f'Cannot recheck image removal: Docker returned {len(inspected_images)} images for one ID')

            eligible_targets = removal_targets(inspected_images, read_record(captured_inputs / 'ownership.json'))

            sys.stdout.write('release' if (image_id, image_reference) in eligible_targets else 'keep')
        case 'select':
            (inspection_path,) = command_options.arguments
            inspected_images = metadata(Path(inspection_path).read_text())
            eligible_targets = removal_targets(inspected_images, read_record(captured_inputs / 'ownership.json'))

            for (image_id, image_reference) in removal_plan(eligible_targets):
                sys.stdout.buffer.write(image_id.encode() + b'\0' + image_reference.encode() + b'\0')
        case 'absent':
            vanished_ids = confirmed_disappearances(captured_inputs, *command_options.arguments)

            sys.stdout.writelines((image_id + '\n') for image_id in vanished_ids)
        case 'mark-retired':
            (repository_directory, engine_endpoint, inventory_filename) = command_options.arguments

            marked_runs = mark_retired_outputs(
                repository_root=Path(repository_directory),
                engine_endpoint=engine_endpoint,
                image_listing=Path(inventory_filename).read_text(),
                output_claims=read_record(captured_inputs / 'claims.json'),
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
