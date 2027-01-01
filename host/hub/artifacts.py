"""Captured file and argument-list primitives shared by host projections."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from acquisition_tool.context import open_regular_file

if TYPE_CHECKING:
    from collections.abc import Iterator


def digest(input_file: Path) -> str:
    """Hash exact captured bytes without loading a wheel into memory."""

    with open_regular_file(input_file) as input_stream:
        return hashlib.file_digest(input_stream, 'sha256').hexdigest()


def copy_input(*, input_path: Path, captured_path: Path) -> str:
    """Capture admitted bytes, preserving relative project/source relationships."""
    captured_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    input_digest = hashlib.sha256()

    with open_regular_file(input_path) as input_stream, captured_path.open('xb') as captured_stream:
        while input_chunk := input_stream.read(1024 * 1024):
            captured_stream.write(input_chunk)
            input_digest.update(input_chunk)

        os.fchmod(captured_stream.fileno(), 0o644)

    return input_digest.hexdigest()


def write_arguments(argv_path: Path, command_arguments: list[str]) -> None:
    """Pass literal argv to Bash without shell interpolation or line splitting."""

    if not all(('\0' not in command_argument) for command_argument in command_arguments):
        raise ValueError(f'Cannot write command arguments to {argv_path}: an argument contains NUL')

    argv_path.write_bytes(b''.join((command_argument.encode() + b'\0') for command_argument in command_arguments))


def tree_inputs(directory: Path) -> dict[str, dict[str, str | int]]:
    """Inventory strict SDK and settings trees without accepting links."""

    return dict(_tree_entries(directory, allow_internal_links=False))


def producer_digests(borrowed_paths: dict[str, str]) -> dict[str, str]:
    """Stream borrowed contexts in stable order independently of producer run names."""
    fingerprints = {}

    for (context_name, context_path) in borrowed_paths.items():
        fingerprint = hashlib.sha256()

        for tree_entry in _tree_entries(Path(context_path), allow_internal_links=True):
            fingerprint.update(json.dumps(tree_entry, sort_keys=True, separators=(',', ':')).encode())

        fingerprints[context_name] = fingerprint.hexdigest()

    return fingerprints


def _tree_entries(context_root: Path, *, allow_internal_links: bool) -> Iterator[tuple[str, dict[str, str | int]]]:
    pending_directories = [context_root]

    while pending_directories:
        parent = pending_directories.pop()
        parent_metadata = parent.lstat()

        if not stat.S_ISDIR(parent_metadata.st_mode):
            raise ValueError(f'Cannot compare captured tree {parent=}: it must be a real directory')

        yield (parent.relative_to(context_root).as_posix(), {'kind': 'directory', 'mode': stat.S_IMODE(parent_metadata.st_mode)})

        with os.scandir(parent) as entries:
            for entry in sorted(entries, key=lambda directory_entry: directory_entry.name):
                path = Path(entry.path)

                if entry.is_symlink():
                    if not allow_internal_links:
                        raise ValueError(f'Cannot compare captured tree {path=}: links are not captured inputs')

                    # Path.readlink() would normalize distinct spellings such as ./tool and tool.
                    link_target = os.readlink(path)

                    if not (not Path(link_target).is_absolute() and path.resolve(strict=True).is_relative_to(context_root)):
                        invalid_link = f'Cannot borrow {path}. Use a relative link inside {context_root} instead of {link_target!r}.'

                        raise ValueError(invalid_link)

                    yield (path.relative_to(context_root).as_posix(), {'kind': 'link', 'target': link_target})

                    continue

                if entry.is_dir(follow_symlinks=False):
                    pending_directories.append(path)
                    continue

                with open_regular_file(path) as stream:
                    file_mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
                    file_digest = hashlib.file_digest(stream, 'sha256').hexdigest()

                yield (path.relative_to(context_root).as_posix(), {'kind': 'file', 'sha256': file_digest, 'mode': file_mode})
