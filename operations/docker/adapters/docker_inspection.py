"""Describe SDK image ownership to the shared retirement owner.

Read the current checker, bootstrap and delivery input IDs. Recognize only
images carrying those SDK ownership labels. Preserve current images and build
receipts; let the shared owner decide whether their remaining aliases and
container references allow removal.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'host/tools'))
from image_retirement import image_identity, metadata
from work import read_image_id


def retained_image_ids(operations_directory: Path) -> set[str]:
    """Keep images named by the SDK's existing, still-retained build receipts."""
    retained_images = set()

    for receipt_name in ('built-image', 'built-bootstrap', 'built-checker'):
        for receipt in operations_directory.glob(f'nmr-provider-tools.*/{receipt_name}'):
            if receipt.is_symlink() or receipt.parent.is_symlink():
                continue

            try:
                retained_images.add(read_image_id(receipt))
            except FileNotFoundError:
                # The owner may remove its receipt after joining its build.
                continue
            except ValueError:
                # A partially written receipt names no image yet. Active work
                # is protected by the shared lease and unfinished-run guard.
                continue

    return retained_images


def sdk_image_ownership(
    inspected_images: list[dict[str, Any]],
    current_inputs: tuple[str, str, str],
    protected_images: set[str]
) -> dict[str, Any]:
    """Translate SDK labels into facts; the shared selector owns deletion rules."""
    (checker_inputs, delivery_recipe, bootstrap_inputs) = current_inputs

    for input_hash in current_inputs:
        if re.fullmatch(r'[0-9a-f]{64}', input_hash) is None:
            raise ValueError(f'Cannot select SDK images: current input identity {input_hash!r} is malformed')

    current_tags = {
        f'nmr-provider-tools/checker:{checker_inputs}',
        f'nmr-provider-tools/checker-bootstrap:{bootstrap_inputs}',
        f'nmr-provider-tools/delivery-recipe:{delivery_recipe}',
    }

    owned_tags = {}
    protected_images = set(protected_images)

    for inspected_image in inspected_images:
        image_id = inspected_image['Id']
        image_labels = inspected_image['Labels'] or {}
        image_tags = inspected_image['RepoTags'] or []

        if current_tags.intersection(image_tags):
            protected_images.add(image_id)

        recorded_inputs = image_labels.get('org.nmr-provider-tools.inputs')

        if not isinstance(recorded_inputs, str) or (re.fullmatch(r'[0-9a-f]{64}', recorded_inputs) is None):
            continue

        image_role = image_labels.get('org.nmr-provider-tools.role')

        if image_role == 'delivery':
            recorded_recipe = image_labels.get('org.nmr-provider-tools.recipe')

            if not isinstance(recorded_recipe, str) or (re.fullmatch(r'[0-9a-f]{64}', recorded_recipe) is None):
                continue

            owned_tags[image_id] = [
                f'nmr-provider-tools/delivery:{recorded_inputs}',
                f'nmr-provider-tools/delivery-recipe:{recorded_recipe}',
            ]

            if recorded_recipe == delivery_recipe:
                protected_images.add(image_id)
        elif image_role == 'checker-bootstrap':
            owned_tags[image_id] = [f'nmr-provider-tools/checker-bootstrap:{recorded_inputs}']

            if recorded_inputs == bootstrap_inputs:
                protected_images.add(image_id)
        elif image_role in (None, 'checker'):
            owned_tags[image_id] = [f'nmr-provider-tools/checker:{recorded_inputs}']

            if recorded_inputs == checker_inputs:
                protected_images.add(image_id)

    return {'owned': owned_tags, 'protected': sorted(protected_images)}


def main() -> None:
    """Publish the SDK facts consumed by this retirement invocation."""
    (inspection_path, current_path, staged_image) = sys.argv[1:]
    current_hashes = Path(current_path).read_text().splitlines()
    (checker_inputs, delivery_recipe, bootstrap_inputs) = current_hashes
    protected_images = retained_image_ids(Path('/tmp'))

    if staged_image:
        protected_images.add(image_identity(staged_image))

    print(
        json.dumps(
            sdk_image_ownership(
                metadata(Path(inspection_path).read_text()),
                (checker_inputs, delivery_recipe, bootstrap_inputs),
                protected_images,
            )
        )
    )


if __name__ == '__main__':
    main()
