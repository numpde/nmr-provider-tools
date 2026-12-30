"""Capture one reviewed release and verify the evidence before contacting its remote."""

import sys
from pathlib import Path

from hub.artifacts import copy_input, digest
from hub.work import read_record


def verify_qualification(test_log: Path, captured_hashes: dict[str, str]) -> None:
    """Match exactly one qualification line to each captured asset, ignoring other worker output."""
    unverified = captured_hashes.copy()

    with test_log.open('rb') as evidence:
        for (line_number, line) in enumerate(evidence, start=1):
            match line.split(maxsplit=3):
                case [b'QUALIFIED_SHA256', checksum, encoded_name]:
                    artifact_name = encoded_name.decode('utf-8')
                case [b'QUALIFIED_SHA256', *_]:
                    raise ValueError(f'Malformed artifact receipt in {test_log} at {line_number=}')
                case _:
                    continue

            if not (artifact_name in unverified):
                raise ValueError(f'Unexpected or repeated artifact name in {test_log} at {line_number=}')

            captured_hash = unverified.pop(artifact_name)

            if not (checksum == captured_hash.encode('ascii')):
                raise ValueError(f'Qualification hash for {artifact_name} in {test_log} must match {captured_hash=}')

    if not (unverified == {}):
        raise ValueError(f'Qualification must include every artifact hash. Missing from {test_log}: {sorted(unverified)}')


def read_inventory(inventory_path: Path) -> dict:
    """Identify the broken record without echoing its contents."""

    try:
        inventory = read_record(inventory_path)
    except (ValueError, RecursionError) as cause:
        raise ValueError(f'Cannot read {inventory_path}: {cause}') from cause

    if not isinstance(inventory, dict):
        raise ValueError(f'Expected a JSON object in {inventory_path}')

    return inventory


def main() -> None:
    """Verify the complete roster, then the subset named by each package record."""
    (prepared_root, publication_root, authored_note, revision, record_name, manifest_name, *asset_names) = sys.argv[1:]
    prepared = Path(prepared_root)
    publication = Path(publication_root)
    assets = publication / 'assets'
    captured_hashes = {}

    for asset_name in asset_names:
        captured_hashes[asset_name] = copy_input(input_path=prepared / 'artifacts' / asset_name, captured_path=assets / asset_name)

    for name in ('release-build.log', 'release-test.log'):
        copy_input(input_path=prepared / name, captured_path=publication / name)

    captured_note_hash = copy_input(input_path=prepared / 'release-notes.md', captured_path=publication / 'release-notes.md')

    if not (digest(Path(authored_note)) == captured_note_hash):
        raise ValueError('Prepared release prose differs from the committed authored note. Prepare the intended source again.')

    verify_qualification(publication / 'release-test.log', captured_hashes)
    del captured_hashes[manifest_name]

    if not (read_inventory(assets / manifest_name) == captured_hashes):
        raise ValueError(f'{manifest_name} must identify the exact captured release files. Prepare the release again.')

    release_record = read_inventory(assets / record_name)

    del captured_hashes[record_name]

    if not ((release_record.get('source_revision') == revision) and (release_record.get('files') == captured_hashes)):
        raise ValueError(f'{record_name} must identify the captured files and {revision=}. Prepare the release again.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as cause:
        print(f'Cannot publish the reviewed release: {cause}', file=sys.stderr)
        raise SystemExit(2) from cause
