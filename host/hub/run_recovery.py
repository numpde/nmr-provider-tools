"""Reconcile one abandoned wrapper using current cooperative-owner evidence."""

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub.work import RUN_NAME, abandon_run, write_record


def require_no_engine_clients(*, process_root: Path = Path('/proc')) -> None:
    """Refuse while any same-user native Docker or Buildx client remains."""
    native_client_names = ('docker', 'docker-buildx', 'buildx')

    for process_directory in process_root.iterdir():
        if not process_directory.name.isdecimal():
            continue

        try:
            if process_directory.stat().st_uid != os.getuid():
                continue

            # Our native clients keep their executable names as kernel comm.
            # Unrelated protected processes need no executable-inspection grant.
            process_name = (process_directory / 'comm').read_text().removesuffix('\n')

            if process_name not in native_client_names:
                continue

            with (process_directory / 'cmdline').open('rb') as command_stream:
                if not command_stream.read(1):
                    continue

            executable_name = (process_directory / 'exe').readlink().name.removesuffix(' (deleted)')
        except FileNotFoundError:
            if process_directory.exists():
                raise RuntimeError(
                    f'Cannot reconcile a wrapper: native-client evidence changed for live PID {process_directory.name}; retry after its owner finishes'
                ) from None

            continue  # Exited processes cannot retain native client work.

        if executable_name in native_client_names:
            raise RuntimeError(f'Cannot reconcile a wrapper while {executable_name=} at {process_directory.name=} remains; let its owner finish')


def require_no_input_borrowers(*, run_directory: Path, inventory: str, observations: str) -> None:
    """Require complete selected-engine metadata and no old input mount."""
    container_ids = inventory.splitlines()

    if not all(re.fullmatch(r'[0-9a-f]{64}', container_id) for container_id in container_ids):
        raise ValueError('Cannot reconcile a wrapper: the engine container inventory contains an incomplete ID')

    observed_containers = [json.loads(observed_line) for observed_line in observations.splitlines()]
    observed_ids = [container['Id'] for container in observed_containers]

    if not (
        (len(container_ids) == len(set(container_ids))) and
        (len(observed_ids) == len(set(observed_ids))) and
        (set(observed_ids) == set(container_ids))
    ):
        raise ValueError('Cannot reconcile a wrapper: container inspection does not cover the complete engine inventory')

    retained_inputs = (run_directory / 'inputs').resolve(strict=True)

    for container in observed_containers:
        labels = container['Labels']
        mounts = container['Mounts']

        if not (((labels is None) or isinstance(labels, dict)) and isinstance(mounts, list)):
            raise ValueError('Cannot reconcile a wrapper: container labels or mounts are not native metadata')

        # Compose retains override filenames as provenance after consuming the
        # model. That label is not a live file grant; actual mounts below and
        # operation ownership labels still prevent retirement.
        if any(
            (run_directory.name in str(label_value))
            for (label_name, label_value) in (labels or {}).items()
            if label_name != 'com.docker.compose.project.config_files'
        ):
            raise RuntimeError(f'Cannot reconcile {run_directory.name}: container {container["Id"]} still labels this run')

        for mount in mounts:
            mount_source = mount['Source']

            if not isinstance(mount_source, str):
                raise ValueError('Cannot reconcile a wrapper: a container mount source is not text')

            if mount_source and not Path(mount_source).is_absolute():
                raise ValueError('Cannot reconcile a wrapper: a container mount source is not an absolute native path')

            source_path = Path(mount_source).resolve() if mount_source else None

            if (
                (source_path is not None) and
                (
                    source_path.is_relative_to(retained_inputs) or retained_inputs.is_relative_to(source_path)
                )
            ):
                raise RuntimeError(f'Cannot reconcile {run_directory.name}: container {container["Id"]} still mounts its retained inputs')


def reconcile(
    *,
    recovery_run: Path,
    checkout_root: Path,
    engine_endpoint: str,
    run_name: str,
    evidence_directory: Path | None = None,
) -> Path:
    """Check current borrowers, then publish only the abandoned wrapper state."""

    if not ((RUN_NAME.fullmatch(run_name) is not None) and run_name.endswith('.in-progress')):
        raise ValueError('Cannot reconcile a wrapper: RUN must name one dated .in-progress directory in this checkout')

    run_directory = checkout_root / 'tmp' / run_name
    captured_inputs = evidence_directory or (recovery_run / 'inputs')

    if not captured_inputs.resolve().is_relative_to((recovery_run / 'inputs').resolve()):
        raise ValueError(f'Cannot reconcile: {evidence_directory=} must remain inside the current operation inputs')

    inventory_before = (captured_inputs / 'container-ids').read_text()
    inventory_after = (captured_inputs / 'container-ids-after').read_text()

    if set(inventory_before.splitlines()) != set(inventory_after.splitlines()):
        raise RuntimeError('Cannot reconcile a wrapper: the engine container inventory changed during inspection; retry when its owners settle')

    require_no_input_borrowers(
        run_directory=run_directory,
        inventory=inventory_before,
        observations=(captured_inputs / 'containers.jsonl').read_text(),
    )

    require_no_engine_clients()

    reconciled_run = abandon_run(
        checkout_root,
        run_directory,
        engine_endpoint=engine_endpoint,
        recovery_run=recovery_run,
    )

    write_record(
        (recovery_run / 'reconciliation.json')
        if captured_inputs == (recovery_run / 'inputs')
        else captured_inputs / 'reconciliation.json',
        {
            'reconciled_run': reconciled_run.name,
            'original_effect_outcome': 'unknown',
            'native_clients_absent': True,
            'input_borrowers_absent': True,
        },
    )

    return reconciled_run


if __name__ == '__main__':
    if len(sys.argv) not in (5, 6):
        raise ValueError('Supply RECOVERY_RUN ROOT ENDPOINT RUN to reconcile one wrapper')

    print(
        reconcile(
            recovery_run=Path(sys.argv[1]),
            checkout_root=Path(sys.argv[2]),
            engine_endpoint=sys.argv[3],
            run_name=sys.argv[4],
            evidence_directory=Path(sys.argv[5]) if len(sys.argv) == 6 else None,
        )
    )
