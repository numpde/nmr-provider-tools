"""Captured file and argument-list primitives shared by host projections."""

import hashlib
import os
import stat
from pathlib import Path

from acquisition_tool.context import open_regular_file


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
    """Inventory every context node without following links or hiding walk errors."""
    inventory = {}
    pending_directories = [directory]

    while pending_directories:
        parent = pending_directories.pop()
        parent_metadata = parent.lstat()

        if not stat.S_ISDIR(parent_metadata.st_mode):
            raise ValueError(f'Cannot compare captured tree {parent=}: it must be a real directory')

        inventory[parent.relative_to(directory).as_posix()] = {
            'kind': 'directory',
            'mode': stat.S_IMODE(parent_metadata.st_mode),
        }

        with os.scandir(parent) as entries:
            for entry in entries:
                path = Path(entry.path)

                if entry.is_symlink():
                    raise ValueError(f'Cannot compare captured tree {path=}: links are not captured inputs')

                if entry.is_dir(follow_symlinks=False):
                    pending_directories.append(path)
                    continue

                with open_regular_file(path) as stream:
                    inventory[path.relative_to(directory).as_posix()] = {
                        'kind': 'file',
                        'sha256': hashlib.file_digest(stream, 'sha256').hexdigest(),
                        'mode': stat.S_IMODE(os.fstat(stream.fileno()).st_mode),
                    }

    return inventory
