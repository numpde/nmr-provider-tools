"""Project captured checkpoint facts for the fixed shared checkpoint recipe."""

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from acquisition_tool.context import materialize_checkout

from hub import image_identity
from hub.image_build import current_build_image
from hub.work import read_record, write_record


# The worker keeps its kernel lease across exec; this is not a lockfile protocol.
# repo-check: allow-module-constant
_PYTHON_VOLUME_LEASE = '''import fcntl
import os
import sys

volume_descriptor = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
lock_mode = {'exclusive': fcntl.LOCK_EX, 'shared': fcntl.LOCK_SH}[sys.argv[2]]

try:
    fcntl.flock(volume_descriptor, lock_mode | fcntl.LOCK_NB)
except BlockingIOError:
    print('Cannot start checkpoint worker: another maintenance worker holds its volume lease.', file=sys.stderr)
    raise SystemExit(75) from None

os.set_inheritable(volume_descriptor, True)
os.execvp(sys.argv[3], sys.argv[3:])
'''

# The curl image has POSIX sh and BusyBox flock; its inherited directory FD owns the lease.
# repo-check: allow-module-constant
_SHELL_VOLUME_LEASE = '''
exec 9<"$1" || { status=$?; printf 'Cannot start checkpoint worker: opening its volume for locking failed (status %s).\\n' "$status" >&2; exit "$status"; }

if flock -xn 9; then
    shift
    exec "$@"
else
    status=$?
    printf 'Cannot start checkpoint worker: flock did not acquire the volume lease (status %s).\\n' "$status" >&2
    exit "$status"
fi
'''


def _checkpoint_volume_source(composition: dict[str, Any]) -> str:
    """Find the one named volume granted to the checkpoint worker services."""
    declared_volumes = composition['volumes']

    volume_sources = list(
        dict.fromkeys(
            mount['source']
            for worker_service in composition['services'].values()
            for mount in worker_service.get('volumes', [])
            if (mount.get('type') == 'volume') and (mount.get('source') in declared_volumes)
        )
    )

    if not (len(volume_sources) == 1):
        raise ValueError('Cannot prepare checkpoint worker: expected one shared named volume in the service grants.')

    return volume_sources[0]


def _checkpoint_volume_target(worker_service: dict[str, Any], volume_source: str) -> str:
    """Resolve the mounted target path for this service's shared checkpoint volume."""

    mounts = [
        mount
        for mount in worker_service.get('volumes', [])
        if (mount.get('type') == 'volume') and (mount.get('source') == volume_source)
    ]

    if not (len(mounts) == 1):
        raise ValueError('Cannot prepare checkpoint worker: expected one mount for the selected named volume.')

    return mounts[0]['target']


def _with_volume_lease(
    worker_service: dict[str, Any],
    *,
    volume_target: str,
    checkpoint_action: str,
) -> dict[str, Any]:
    """Keep checkpoint maintenance ownership with the process accessing the volume."""
    worker_service = dict(worker_service)
    original_entrypoint = worker_service['entrypoint']

    if checkpoint_action == 'download':
        worker_service['entrypoint'] = [
            '/bin/sh',
            '-c',
            _SHELL_VOLUME_LEASE,
            'checkpoint-volume-lease',
            volume_target,
            *original_entrypoint,
        ]
    else:
        lease_mode = 'shared' if checkpoint_action == 'verify' else 'exclusive'

        worker_service['entrypoint'] = [
            original_entrypoint[0],
            '-I',
            '-B',
            '-c',
            _PYTHON_VOLUME_LEASE,
            volume_target,
            lease_mode,
            *original_entrypoint,
        ]

    return worker_service


def capture(*, repository_root: Path, operation_run: Path) -> None:
    """Retain one coherent source selection before any worker borrows it."""

    source_identity = materialize_checkout(
        repository_root=repository_root,
        capture_directory=operation_run / 'inputs/repository',
    )

    write_record(operation_run / 'weights.json', {'source_sha256': source_identity})


def prepare(operation_run: Path, checkpoint_action: str) -> None:
    """Select declared grants; acquisition supplies network and worker retirement."""
    captured_inputs = operation_run / 'inputs'
    composition = read_record(captured_inputs / 'compose.json')
    image_declarations = read_record(captured_inputs / 'images.json')
    volume_source = _checkpoint_volume_source(composition)
    checkpoint_volume = composition['volumes'][volume_source]['name']
    operation_request = read_record(captured_inputs / 'request.json')
    repository_root = operation_run.parent.parent
    engine_endpoint = operation_request['engine']

    # Resolve declarations to the images actually imported or built in this store.
    python_base = image_identity.acquired_image(
        repository_root,
        engine_endpoint,
        image_declarations['x-build-targets']['provider']['x-package']['base'],
    )

    (captured_inputs / 'base.txt').write_text(python_base + '\n')
    (captured_inputs / 'volume.txt').write_text(checkpoint_volume + '\n')

    if checkpoint_action == 'watch':
        write_record(
            operation_run / 'weights.json',
            read_record(operation_run / 'weights.json')
            | {
                'operation': checkpoint_action,
                'volume': checkpoint_volume,
                'image': python_base,
            },
        )

        return

    volume_declaration = {volume_source: {'external': True, 'name': checkpoint_volume}}
    checkpoint_service = dict(composition['services'][checkpoint_action])
    volume_target = _checkpoint_volume_target(checkpoint_service, volume_source)

    checkpoint_service.pop('build', None)
    checkpoint_service.pop('depends_on', None)
    checkpoint_service.pop('network_mode', None)

    if checkpoint_action == 'download':
        checkpoint_service['image'] = image_identity.acquired_image(
            repository_root,
            engine_endpoint,
            checkpoint_service['image']
        )
    else:
        checkpoint_service['image'] = current_build_image(
            repository_root,
            'weights-sanitize',
            engine_endpoint,
            selection_run=operation_run
        )

    checkpoint_service = _with_volume_lease(
        checkpoint_service,
        volume_target=volume_target,
        checkpoint_action=checkpoint_action,
    )

    worker_role = 'worker-online' if checkpoint_action == 'download' else 'worker-offline'
    worker_declaration = {'services': {worker_role: checkpoint_service}, 'volumes': volume_declaration}

    write_record(captured_inputs / 'worker.json', worker_declaration)

    if checkpoint_action == 'download':
        initialization_service = dict(composition['services']['volume-init'])
        initialization_volume_target = _checkpoint_volume_target(initialization_service, volume_source)

        initialization_service.pop('network_mode', None)

        initialization_service['image'] = image_identity.acquired_image(
            repository_root,
            engine_endpoint,
            initialization_service['image']
        )

        initialization_service = _with_volume_lease(
            initialization_service,
            volume_target=initialization_volume_target,
            checkpoint_action='download',
        )

        write_record(
            captured_inputs / 'initialize.json',
            {'services': {'worker-offline': initialization_service}, 'volumes': volume_declaration},
        )

    write_record(
        operation_run / 'weights.json',
        read_record(operation_run / 'weights.json')
        | {
            'operation': checkpoint_action,
            'volume': checkpoint_volume,
            'configuration_sha256': hashlib.sha256((captured_inputs / 'worker.json').read_bytes()).hexdigest(),
        },
    )


def main() -> None:
    """Run one pure phase of the fixed checkpoint transaction."""
    argument_parser = argparse.ArgumentParser(description=__doc__)
    subcommands = argument_parser.add_subparsers(dest='phase', required=True)
    capture_arguments = subcommands.add_parser('capture')

    capture_arguments.add_argument('repository_root', type=Path)
    capture_arguments.add_argument('operation_run', type=Path)
    prepare_arguments = subcommands.add_parser('prepare')

    prepare_arguments.add_argument('operation_run', type=Path)
    prepare_arguments.add_argument('checkpoint_action', choices=('download', 'verify', 'sanitize', 'watch'))
    selected_arguments = argument_parser.parse_args()

    if selected_arguments.phase == 'capture':
        capture(repository_root=selected_arguments.repository_root, operation_run=selected_arguments.operation_run)
    else:
        prepare(selected_arguments.operation_run, selected_arguments.checkpoint_action)


if __name__ == '__main__':
    main()
