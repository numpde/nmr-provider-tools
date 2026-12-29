"""Immutable external image identities and retained acquisition lookup."""

import hashlib
import os
import re
from pathlib import Path

from hub.work import RetainedRun, run_lock, run_snapshot


# Reserved for producer-owned retention references, separate from Compose names.
# repo-check: allow-module-constant
BUILD_REPOSITORY_PREFIX = 'nmr-provider-tools/build/'


def build_output_tag(repository_root: Path, profile_name: str) -> str:
    """Name the first private retention tag for a checkout and build profile."""
    scope = os.fsencode(repository_root.resolve()) + b'\0' + profile_name.encode()

    return BUILD_REPOSITORY_PREFIX + hashlib.sha256(scope).hexdigest() + ':local'


def is_build_repository(repository: str) -> bool:
    """Recognize the reserved producer namespace without granting ownership."""

    return (re.fullmatch(re.escape(BUILD_REPOSITORY_PREFIX) + '[0-9a-f]{64}', repository) is not None)


def image_id(digest_text: object) -> str:
    """Admit the immutable reference returned by this build invocation."""

    if not ((type(digest_text) is str) and (re.fullmatch(r'sha256:[0-9a-f]{64}', digest_text) is not None)):
        raise ValueError('Cannot admit image identity: require sha256: followed by 64 lowercase hexadecimal digits')

    return digest_text


def immutable_image(image_reference: str) -> str:
    """Require declared base and resolver bytes, rather than mutable tag lookup."""

    if not (
        isinstance(image_reference, str) and
        (re.fullmatch(r'(?:[^\s@]+@)?sha256:[0-9a-f]{64}', image_reference) is not None)
    ):
        raise ValueError(f'Cannot select package image {image_reference!r}: declare its immutable SHA-256 reference')

    return image_reference


def acquired_image(repository_root: Path, engine_endpoint: str, image_reference: str) -> str:
    """Select the latest completed batch that imported this immutable source.

    The run owner admits records and keeps them stable during selection. An
    unrelated later batch does not change the identity of this requested source.
    """
    immutable_image(image_reference)

    if image_reference.startswith('sha256:'):
        return image_reference

    with run_lock(repository_root) as retained_parent:
        (retained_runs, _protected) = run_snapshot(retained_parent)

        return retained_image(retained_runs, engine_endpoint, image_reference)


def retained_image(retained_runs: dict[str, RetainedRun], engine_endpoint: str, image_reference: str) -> str:
    """Resolve bases and named contexts against the same locked history as their build."""
    immutable_image(image_reference)

    if image_reference.startswith('sha256:'):
        return image_reference

    acquisitions = [
        (*retained_run.completion_order, selected_image['id'])
        for retained_run in retained_runs.values()
        if
        (retained_run.request_facts['operation'] == 'image-acquire') and
        (retained_run.request_facts['engine'] == engine_endpoint) and
        (retained_run.output_facts is not None) and
        (retained_run.output_facts['outcome'] == 'success')
        for selected_image in retained_run.output_facts['images']
        if selected_image['reference'] == image_reference
    ]

    if not acquisitions:
        raise FileNotFoundError(
            f'Cannot select {image_reference}: this checkout has no completed acquisition into {engine_endpoint}. Run make images/acquire for the selected engine before retrying.'
        )

    return image_id(max(acquisitions)[2])
