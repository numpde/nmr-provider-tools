"""Observe bounded provider bootstrap grants without retaining file contents."""

import hashlib
import json
import os
from pathlib import Path
import stat

from provider_core.container_guard import require_container
from provider_core.startup_file import StartupFileRejected, file_generation

require_container()

MAX_BOOTSTRAP_BYTES = 16 * 1024 * 1024
MAX_BOOTSTRAP_FILES = 4096


class IntentUnavailable(ValueError):
    """A bootstrap namespace cannot justify skipping deployment effects."""


def digest(value: object) -> str:
    return (
        hashlib
        .sha256(
            json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        )
        .hexdigest()
    )


def _file_digest(descriptor: int, budget: list[int], expected_bytes: int) -> str:
    """Stream one regular grant within the shared byte allowance."""
    checksum = hashlib.sha256()
    observed_bytes = 0

    while True:
        chunk = os.read(descriptor, min(65536, budget[1] + 1))

        if not chunk:
            break

        observed_bytes += len(chunk)
        budget[1] -= len(chunk)

        if budget[1] < 0:
            raise IntentUnavailable('Cannot identify provider startup inputs: the bounded byte inventory is exceeded')

        checksum.update(chunk)

    if observed_bytes != expected_bytes:
        raise IntentUnavailable('Cannot identify provider startup inputs: a selected file changed during observation')

    return checksum.hexdigest()


def _grant_digest(
    path: Path,
    budget: list[int],
    *,
    configuration_source: Path | None,
    configuration_generation: tuple[int, int, int, int] | None,
) -> str:
    """Hash one granted file/tree without following links or retaining contents."""

    def visit(name: str, parent: int | None, selected: Path) -> str:
        if selected == configuration_source:
            return digest(['configuration-snapshot', configuration_generation])

        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)

        try:
            before = os.fstat(descriptor)
            budget[0] -= 1

            if budget[0] < 0:
                raise IntentUnavailable('Cannot identify provider startup inputs: the bounded file inventory is exceeded')

            if stat.S_ISREG(before.st_mode):
                captured = ['file', file_generation(before), _file_digest(descriptor, budget, before.st_size)]
            elif stat.S_ISDIR(before.st_mode):
                captured = [
                    'directory',
                    file_generation(before),
                    [
                        (leaf, visit(leaf, descriptor, selected / leaf))
                        for leaf in sorted(os.listdir(descriptor))
                    ],
                ]
            else:
                raise IntentUnavailable('Cannot identify provider startup inputs: a grant is not an ordinary file or directory')

            after = os.fstat(descriptor)

            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise IntentUnavailable('Cannot identify provider startup inputs: a grant changed during observation')

            return digest(captured)
        finally:
            os.close(descriptor)

    return visit(str(path), None, path)


def observe(paths: list[str], *, config_source: str | None = None) -> dict[str, object]:
    """Read exactly the projected container paths under their ordinary UID."""
    budget = [MAX_BOOTSTRAP_FILES, MAX_BOOTSTRAP_BYTES]

    try:
        configuration_source = Path(config_source) if config_source is not None else None
        revision = None
        configuration_generation = None

        if configuration_source is not None:
            from provider_core.configuration import ConfigurationSnapshot

            # The storage boundary owns this revision, including a future DB
            # backend. Do not read or decode the bootstrap TOML a second time.
            configuration = ConfigurationSnapshot.load(configuration_source)

            revision = hashlib.sha256(configuration.revision_bytes).hexdigest()
            configuration_generation = configuration.bootstrap_generation

        fingerprints = {
            path: _grant_digest(
                Path(path),
                budget,
                configuration_source=configuration_source,
                configuration_generation=configuration_generation,
            )
            for path in sorted(set(paths))
        }
    except (OSError, IntentUnavailable, StartupFileRejected) as cause:
        from provider_core.diagnostics import failure_evidence, failure_evidence_json
        import sys

        evidence = failure_evidence(cause, secrets=())

        print(
            'Startup identity unavailable: '
            + failure_evidence_json(evidence, secrets=(), maximum_bytes=16384).decode('utf-8'),
            file=sys.stderr,
        )

        return {'status': 'unavailable', 'exception_type': type(cause).__name__}

    return {'status': 'observed', 'sha256': digest({'configuration': revision, 'files': fingerprints})}
