"""Capture fixed build inputs, export verified wheels and admit Bake output."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from work import publish_images, read_image_id, read_record, run_lock, write_record

# The archive root owns the acquisition package beside tools/.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from acquisition_tool.context import materialize_git, resolve_context_path, source_git


def image_id(digest_text: object) -> str:
    """Admit the immutable reference returned by this build invocation."""

    if (type(digest_text) is not str) or (re.fullmatch(r'sha256:[0-9a-f]{64}', digest_text) is None):
        raise ValueError('Cannot admit Bake output: expected one complete immutable image ID')

    return digest_text


def digest(input_file: Path) -> str:
    """Hash exact captured bytes without loading a wheel into memory."""

    with input_file.open('rb') as input_stream:
        return hashlib.file_digest(input_stream, 'sha256').hexdigest()


def capture_inputs(
    *,
    project_file: Path,
    lock_file: Path,
    wheelhouse_archive: Path,
    tool_sha256: str,
    captured_inputs: Path
) -> None:
    """Copy the explicitly declared bytes before any worker can consume them."""
    shutil.copyfile(project_file, captured_inputs / 'pyproject.toml')
    shutil.copyfile(lock_file, captured_inputs / 'pylock.toml')

    if json.loads((captured_inputs / 'pylock.toml').read_text()).get('project-sha256') != digest(
        captured_inputs / 'pyproject.toml'
    ):
        raise ValueError('Cannot capture build inputs: the lock was not resolved from the selected project declaration')

    shutil.copyfile(wheelhouse_archive, captured_inputs / 'wheelhouse.pyz')

    if digest(captured_inputs / 'wheelhouse.pyz') != tool_sha256:
        raise ValueError('Cannot capture build inputs: Wheelhouse bytes differ from the selected tool pin')

    captured_inputs.chmod(0o755)

    for wheel_filename in ('pyproject.toml', 'pylock.toml', 'wheelhouse.pyz'):
        (captured_inputs / wheel_filename).chmod(0o644)


def wheel_destinations(selection_entries: list[dict[str, str]], destination_directory: str) -> dict:
    """Preserve exact source identities while projecting a caller's container path."""
    destination_root = PurePosixPath(destination_directory)

    if not destination_root.is_absolute() or ('..' in destination_root.parts):
        raise ValueError('Cannot map wheels: the destination directory must be an absolute container path')

    destination_entries = []

    for wheel_artifact in selection_entries:
        if PurePosixPath(wheel_artifact['source_path']) != (PurePosixPath('/pool') / wheel_artifact['filename']):
            raise ValueError('Cannot map wheels: a selected source is outside the pool mount')

        destination_entries.append(
            {
                'source_path': wheel_artifact['source_path'],
                'sha256': wheel_artifact['sha256'],
                'destination': str(destination_root / wheel_artifact['filename']),
            }
        )

    return {'artifacts': destination_entries}


def export_wheels(*, repository_root: Path, run_directory: Path, wheel_pool: Path) -> None:
    """Retain the verified selection and its exact relocatable installation map."""
    captured_inputs = run_directory / 'inputs'
    selection_entries = json.loads((captured_inputs / 'checked.json').read_text())['artifact_entries']
    destinations = wheel_destinations(selection_entries, '/wheels')

    with run_lock(repository_root):
        build_request = read_record(captured_inputs / 'request.json')

        build_request['wheels'] = [
            {'filename': item['filename'], 'sha256': item['sha256']}
            for item in selection_entries
        ]

        write_record(captured_inputs / 'request.json', build_request)

    wheels_directory = captured_inputs / 'wheels'

    wheels_directory.mkdir()

    for wheel_artifact in selection_entries:
        pool_wheel = wheel_pool / wheel_artifact['filename']
        retained_wheel = wheels_directory / wheel_artifact['filename']

        with pool_wheel.open('rb') as pool_stream, retained_wheel.open('xb') as retained_stream:
            shutil.copyfileobj(pool_stream, retained_stream, length=65536)

        if digest(retained_wheel) != wheel_artifact['sha256']:
            raise ValueError('Cannot export selected wheel: retained bytes differ from the verified SHA-256')

    (captured_inputs / 'destinations.json').write_text(json.dumps(destinations))
    (captured_inputs / 'scratch').mkdir(mode=0o700)


def capture_target(root, revision, target, destination):
    (root, destination) = (Path(root).resolve(strict=True), Path(destination))
    (selectors, submodules) = ([], {})
    contexts = {'context': target.get('context', '.')}

    contexts.update({('contexts.' + name): value for (name, value) in target.get('contexts', {}).items()})
    projected = dict(target)
    projected['contexts'] = dict(target.get('contexts', {}))
    source = destination / 'source'
    resolved = {}

    for (name, value) in contexts.items():
        if value.startswith(('docker-image://', 'target:')):
            if name == 'context':
                raise ValueError('Primary context must be a local filesystem context')

            continue

        path = resolve_context_path(root, value)
        entry = source_git(root, 'ls-tree', revision, '--', path).split(b'\t', 1)[0].split()

        if (len(entry) == 3) and (entry[0] == b'160000'):
            # Only an explicitly authored context crosses this parent Gitlink.
            pinned = entry[2].decode('ascii')

            module = root / path

            if source_git(module, 'rev-parse', 'HEAD').decode().strip() != pinned:
                raise ValueError(f'Context {path} HEAD differs from parent Gitlink')

            submodules[path] = pinned
        else:
            selectors.append(path)

        resolved[name] = path

    main = resolved['context']
    recipe = target.get('dockerfile', 'Dockerfile')
    recipe_path = resolve_context_path(root, str(Path(main) / recipe))

    selectors.append(recipe_path)
    specific_ignore = recipe_path + '.dockerignore'

    if source_git(root, 'ls-tree', revision, '--', specific_ignore):
        selectors.append(specific_ignore)

    destination.mkdir(mode=0o755)
    inventory = materialize_git(root, revision, source, sorted(set(selectors)))

    for (path, pinned) in submodules.items():
        module_target = source / path

        if module_target.exists():
            module_target.rmdir()  # Parent snapshot Gitlink is an empty directory.

        entries = materialize_git(root / path, pinned, module_target, ['.'])

        inventory.extend(dict(item, path=path + '/' + item['path']) for item in entries)

    projected['context'] = str(source / main)
    projected['dockerfile'] = str(source / recipe_path)

    for (name, path) in resolved.items():
        if name != 'context':
            projected['contexts'][name.removeprefix('contexts.')] = str(source / path)

    return (projected, inventory)


def capture_declaration(repository_root, run_directory):
    captured = run_directory / 'inputs'
    revision = read_record(captured / 'request.json')['revision']
    entries = materialize_git(repository_root, revision, captured / 'declaration', ['compose/images.yaml'])

    write_record(captured / 'sources.json', {'declaration': entries, 'contexts': []})


def capture_contexts(repository_root, run_directory, profile):
    captured = run_directory / 'inputs'
    request = read_record(captured / 'request.json')
    target = read_record(captured / 'bake.json')['target'][profile]
    (plan, entries) = capture_target(repository_root, request['revision'], target, captured / 'source-capture')
    sources = json.loads((captured / 'sources.json').read_text())
    sources['contexts'] = entries

    write_record(captured / 'sources.json', sources)
    write_record(captured / 'bake.json', {'target': {profile: plan}})

    with run_lock(repository_root):
        request = read_record(captured / 'request.json')
        request['source_sha256'] = digest(captured / 'sources.json')
        request['bake_sha256'] = digest(captured / 'bake.json')

        write_record(captured / 'request.json', request)


def main(arguments: list[str]) -> None:
    """Run a fixed build phase selected by the owning shell transaction."""
    (phase, *phase_arguments) = arguments

    if phase == 'declaration':
        capture_declaration(Path(phase_arguments[0]), Path(phase_arguments[1]))

        return

    if phase == 'contexts':
        capture_contexts(Path(phase_arguments[0]), Path(phase_arguments[1]), phase_arguments[2])

        return

    if phase == 'rootless':
        if 'name=rootless' not in read_record(Path(phase_arguments[0])):
            raise ValueError('Resolver scratch requires a rootless engine so host files retain the invoking user')

        return

    if phase == 'export':
        export_wheels(
            repository_root=Path(phase_arguments[0]),
            run_directory=Path(phase_arguments[1]),
            wheel_pool=Path(phase_arguments[2]),
        )

        return

    if phase == 'publish':
        (repository_root, run_directory, profile) = (
            Path(phase_arguments[0]),
            Path(phase_arguments[1]),
            phase_arguments[2],
        )

        captured_inputs = run_directory / 'inputs'
        image_tags = read_record(captured_inputs / 'bake.json')['target'][profile]['tags']

        if (
            (type(image_tags) is not list) or
            (not image_tags) or
            any(
                ((type(tag) is not str) or (not tag))
                for tag in image_tags
            )
        ):
            raise ValueError('Cannot publish Bake output: original target tags are missing')

        publish_images(repository_root, run_directory, captured_inputs / 'image.id', image_tags)

        return

    (run_directory, profile) = (Path(phase_arguments[0]), phase_arguments[1])
    captured_inputs = run_directory / 'inputs'

    if phase == 'identity':
        metadata = read_record(captured_inputs / 'scratch/build-result.json')
        manifest_digest = image_id(metadata[profile]['containerimage.digest'])

        (captured_inputs / 'candidate.id').write_text(manifest_digest + '\n')
    elif phase == 'admit':
        # The immutable manifest identifies the inspect request. Docker returns
        # its configuration ID, which can differ from the manifest digest.
        image_identity = read_image_id(captured_inputs / 'image-observed')

        (captured_inputs / 'image.id').write_text(image_identity + '\n')
    else:
        raise ValueError(f'Unknown Bake result action: {phase}')


if __name__ == '__main__':
    main(sys.argv[1:])
