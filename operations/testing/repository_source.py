"""Freeze public source metadata and project the retained test capture."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import sys

if not __package__:
    source_root = pathlib.Path(__file__).resolve().parents[2]

    sys.path[:0] = [
        str(source_root / 'host'),
        str(source_root / 'packages/acquisition'),
        str(source_root / 'packages/type-requirements/src'),
    ]

from acquisition_tool.context import PRIVATE_SOURCE_PATHS, is_private_source_path, open_regular_file


PRIVATE_ROOT_ENTRIES = tuple(
    sorted(
        {
            '.git',
            *(
                path
                for path in PRIVATE_SOURCE_PATHS
                if '/' not in path
            ),
        }
    ),
)

_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
SOURCE_TREE_MANIFEST = pathlib.Path('/repository-source-inventory/root-entries')


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return 'f'

    if stat.S_ISDIR(mode):
        return 'd'

    if stat.S_ISLNK(mode):
        return 'l'

    return 'o'


def _private_path(relative_path: str) -> bool:
    return ('.git' in pathlib.PurePosixPath(relative_path).parts) or is_private_source_path(relative_path)


def _safe_root(root: pathlib.Path) -> pathlib.Path:
    root = pathlib.Path(root).absolute()

    if not ((root == root.resolve(strict=True)) and stat.S_ISDIR(root.lstat().st_mode)):
        raise ValueError(f'Cannot capture repository source: {root=} must be a physical directory')

    return root


def _walk(root: pathlib.Path, *, prune_private: bool) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []

    def visit(directory: pathlib.Path, parent_relative: str) -> None:
        with os.scandir(directory) as children:
            child_entries = sorted(children, key=lambda child: child.name)

        for child in child_entries:
            relative_path = f'{parent_relative}/{child.name}' if parent_relative else child.name
            child_stat = child.stat(follow_symlinks=False)
            kind = _kind(child_stat.st_mode)

            entries.append({'kind': kind, 'path': relative_path})

            if (kind == 'd') and (not (prune_private and _private_path(relative_path))):
                visit(pathlib.Path(child.path), relative_path)

    visit(root, '')

    return entries


def collect_source_metadata(root: pathlib.Path) -> list[dict[str, str]]:
    """Record names and node kinds without opening file contents or following links."""

    return _walk(_safe_root(root), prune_private=True)


def read_source_entries(manifest_path: pathlib.Path) -> list[dict[str, str]]:
    """Read the finalized source-tree manifest as ordered plain entry mappings."""
    manifest = json.loads(pathlib.Path(manifest_path).read_text(encoding='utf-8'))

    if not isinstance(manifest, dict):
        raise TypeError(f'Invalid source-tree manifest type in {manifest_path}: {type(manifest)}')

    if (set(manifest) != {'entries'}) or not isinstance(manifest['entries'], list):
        raise ValueError(f'Cannot read {manifest_path=}: expected an object containing one entries list')

    observed_paths = set()

    for entry in manifest['entries']:
        if not isinstance(entry, dict) or (set(entry) != {'kind', 'path', 'exposure'}):
            raise ValueError(f'Cannot read {manifest_path=}: {entry=} must contain kind, path and exposure')

        if (
            not isinstance(entry['kind'], str) or
            (entry['kind'] not in {'f', 'd', 'l', 'o'}) or
            not isinstance(entry['exposure'], str) or
            (entry['exposure'] not in {'source', 'metadata'})
        ):
            raise ValueError(f'Cannot read {manifest_path=}: {entry=} must use kind f, d, l or o and exposure source or metadata')

        if not isinstance(entry['path'], str):
            raise ValueError(f'Cannot read {manifest_path=}: {entry=} must provide a string path')

        path_parts = pathlib.PurePosixPath(entry['path'])

        if (
            (not entry['path']) or
            (not path_parts.parts) or
            path_parts.is_absolute() or
            (path_parts.as_posix() != entry['path']) or
            ('..' in path_parts.parts) or
            _CONTROL.search(entry['path'])
        ):
            raise ValueError(f'Cannot read {manifest_path=}: {entry["path"]=} must be a canonical relative path without control characters')

        if entry['path'] in observed_paths:
            raise ValueError(f'Cannot read source metadata: {manifest_path=}, repeated path {entry["path"]=}')

        observed_paths.add(entry['path'])

    return manifest['entries']


def _write_new(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open('xb') as output:
        output.write(data)


def _run_paths(*, root: pathlib.Path, run_directory: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    root = _safe_root(root)
    run_directory = pathlib.Path(run_directory).absolute()
    inputs = run_directory / 'inputs'

    if (
        not run_directory.is_dir() or
        (run_directory != run_directory.resolve(strict=True)) or
        not inputs.is_dir() or
        (inputs != inputs.resolve(strict=True))
    ):
        raise ValueError(f'Cannot capture source view: {run_directory=} and {inputs=} must be existing physical directories')

    return (root, inputs)


def collect(*, root: pathlib.Path, run_directory: pathlib.Path) -> None:
    """Capture original path and kind metadata before editable-source capture."""
    (root, inputs) = _run_paths(root=root, run_directory=run_directory)
    before = {'entries': collect_source_metadata(root)}

    _write_new(inputs / 'source-tree-before.json', (json.dumps(before, sort_keys=True, indent=2) + '\n').encode())


def _projection_entries(*, captured: pathlib.Path, destination: pathlib.Path) -> list[str]:
    """Copy regular files and preserve links without ever traversing them."""
    top_level: list[str] = []

    def visit(*, source_dir: pathlib.Path, destination_dir: pathlib.Path, parent_relative: str) -> None:
        with os.scandir(source_dir) as children:
            child_entries = sorted(children, key=lambda child: child.name)

        for child in child_entries:
            relative_path = f'{parent_relative}/{child.name}' if parent_relative else child.name

            if _private_path(relative_path):
                continue

            source_path = pathlib.Path(child.path)
            destination_path = destination_dir / child.name
            child_stat = child.stat(follow_symlinks=False)
            kind = _kind(child_stat.st_mode)

            if not parent_relative:
                if _CONTROL.search(child.name) or (',' in child.name):
                    raise ValueError(f'Cannot bind public source: {child.name=} must contain neither commas nor control characters')

                top_level.append(child.name)

            match kind:
                case 'd':
                    destination_path.mkdir()
                    destination_path.chmod(0o755)
                    visit(source_dir=source_path, destination_dir=destination_path, parent_relative=relative_path)
                case 'f':
                    public_mode = 0o755 if child_stat.st_mode & 0o111 else 0o644

                    # Acquisition verification requires single-link files.
                    # Separate inodes also keep view writes or mode changes
                    # from altering the retained source evidence.
                    with (
                        open_regular_file(source_path) as captured_file,
                        destination_path.open('xb') as public_file,
                    ):
                        shutil.copyfileobj(captured_file, public_file)
                        os.fchmod(public_file.fileno(), public_mode)
                case 'l':
                    destination_path.symlink_to(source_path.readlink())
                case _:
                    raise ValueError(f'Cannot expose {relative_path=}, {kind=}: only regular files, directories and symlinks are supported')

    destination.mkdir()
    destination.chmod(0o755)
    visit(source_dir=captured, destination_dir=destination, parent_relative='')

    return top_level


def project(*, root: pathlib.Path, run_directory: pathlib.Path) -> None:
    """Verify metadata stability and project the retained capture for mounts."""
    (root, inputs) = _run_paths(root=root, run_directory=run_directory)
    before_path = inputs / 'source-tree-before.json'

    if before_path.is_symlink() or not stat.S_ISREG(before_path.lstat().st_mode):
        raise ValueError(f'Cannot project source: {before_path=} must be a regular metadata file')

    before = json.loads(before_path.read_text(encoding='utf-8'))

    if not isinstance(before, dict) or (set(before) != {'entries'}):
        raise ValueError(f'Cannot project source: {before_path=} must contain one entries object')

    current_entries = collect_source_metadata(root)

    if before['entries'] != current_entries:
        raise ValueError(f'Source tree names or node kinds changed during capture: {root=}. Rerun from a stable tree')

    captured = inputs / 'repository'

    if not captured.is_dir() or (captured != captured.resolve(strict=True)):
        raise ValueError(f'Cannot project source: {captured=} must be a physical directory')

    if (',' in str(captured)) or _CONTROL.search(str(captured)):
        raise ValueError(f'Cannot bind source: {captured=} must contain neither commas nor control characters')

    projected = inputs / 'public-source'
    top_level = _projection_entries(captured=captured, destination=projected)
    projected_entries = _walk(projected, prune_private=False)
    projected_paths = {entry['path']: entry['kind'] for entry in projected_entries}
    expected_nodes = {(entry['path'], entry['kind']) for entry in current_entries if not _private_path(entry['path'])}
    unexpected_nodes = sorted(set(projected_paths.items()) - expected_nodes)

    if unexpected_nodes:
        raise ValueError(f'Cannot project source: retained nodes lack matching public host metadata, {unexpected_nodes=}')

    final_entries = [
        {
            'kind': entry['kind'],
            'path': entry['path'],
            'exposure': 'source' if projected_paths.get(entry['path']) == entry['kind'] else 'metadata',
        }
        for entry in current_entries
    ]

    manifest_bytes = (json.dumps({'entries': final_entries}, sort_keys=True, indent=2) + '\n').encode()

    _write_new(inputs / 'source-tree.json', manifest_bytes)

    _write_new(
        run_directory / 'outputs/source-view.json',
        (
            json.dumps(
                {
                    'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
                    'source_nodes': sum(
                        (entry['exposure'] == 'source')
                        for entry in final_entries
                    ),
                    'metadata_nodes': sum(
                        (entry['exposure'] == 'metadata')
                        for entry in final_entries
                    ),
                    'roots': [
                        entry
                        for entry in final_entries
                        if '/' not in entry['path']
                    ],
                },
                sort_keys=True,
                indent=2,
            )
            + '\n'
        ).encode(),
    )

    mount_arguments: list[str] = []

    for name in top_level:
        if _CONTROL.search(name) or (',' in name):
            raise ValueError(f'Cannot bind public source: {name=} must contain neither commas nor control characters')

        source = projected / name

        if source.is_symlink():
            raise ValueError(f'Cannot bind public source: {name=} must be a physical file or directory')

        mount_arguments.extend(('--mount', f'type=bind,src={source},dst=/workspace/{name},readonly'))

    _write_new(inputs / 'source-mounts.argv', ''.join(f'{argument}\0' for argument in mount_arguments).encode())


def main(arguments: list[str] | None = None) -> int:
    """Collect metadata or project one retained repository-check source capture."""
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)

    commands.add_parser('private-roots')

    for command in ('collect', 'project', 'snapshot'):
        source_parser = commands.add_parser(command)

        source_parser.add_argument('root', type=pathlib.Path)
        source_parser.add_argument('run', type=pathlib.Path)

    options = parser.parse_args(arguments)

    if options.command == 'private-roots':
        sys.stdout.write('\n'.join(PRIVATE_ROOT_ENTRIES) + '\n')
    elif options.command == 'collect':
        collect(root=options.root, run_directory=options.run)
    elif options.command == 'project':
        project(root=options.root, run_directory=options.run)
    else:
        # The SDK checks its own candidate capture owner. Using an older
        # installed hub here would combine two private-path policy revisions.
        from hub.image_build import capture_tests

        collect(root=options.root, run_directory=options.run)
        capture_tests(repository_root=options.root, operation_run=options.run)
        project(root=options.root, run_directory=options.run)

    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        sys.stderr.write(f'repository-source: {error}\n')
        raise SystemExit(2) from error
