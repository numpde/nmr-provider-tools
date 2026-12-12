"""Immutable external image identities and retained acquisition lookup."""

import re
from pathlib import Path

from hub.work import run_lock, run_snapshot


def image_id(digest_text: object) -> str:
    """Admit the immutable reference returned by this build invocation."""

    if not ((type(digest_text) is str) and (re.fullmatch(r'sha256:[0-9a-f]{64}', digest_text) is not None)):
        raise ValueError('Cannot admit Bake output: expected one complete immutable image ID')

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

        acquisitions = [
            (completed_at, run_directory.name, selected_image['id'])
            for (run_directory, run_request, output_facts, completed_at) in retained_runs.values()
            if
            (run_request['operation'] == 'image-acquire') and
            (run_request['engine'] == engine_endpoint) and
            (output_facts is not None) and
            (output_facts['outcome'] == 'success')
            for selected_image in output_facts['images']
            if selected_image['reference'] == image_reference
        ]

        if not acquisitions:
            raise FileNotFoundError(f'Cannot select {image_reference}: this checkout has no completed acquisition into {engine_endpoint}')

        return image_id(max(acquisitions)[2])
