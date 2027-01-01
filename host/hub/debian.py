"""Resolve Debian archives once against authenticated snapshots and replay them offline."""

import hashlib
import os
import platform
import re
import shlex
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from acquisition_tool.adapters.public_release import open_https
from acquisition_tool.context import open_regular_file

from hub import artifacts
from hub.work import read_record, write_record


def snapshot_url(archive: str, timestamp: str) -> str:
    """Select only Debian's historical archive namespace."""

    return f'https://snapshot.debian.org/archive/{archive}/{timestamp}/'


def require_snapshot(timestamp: str) -> None:
    """Reject future cutoffs that could choose different signed indexes on each run."""
    cutoff = datetime.strptime(timestamp, '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)

    if not ((cutoff.strftime('%Y%m%dT%H%M%SZ') == timestamp) and (cutoff <= datetime.now(UTC))):
        raise ValueError(f'Cannot lock Debian packages with {timestamp=}. Select a past UTC snapshot, e.g. 20261222T000000Z.')


def resolve(stage: Path, output: Path) -> None:
    """Only this worker runs APT. The pinned Python base supplies dpkg status and trust roots."""
    inputs = read_record(stage / 'package.json')
    timestamp = inputs['snapshot']

    suite = platform.freedesktop_os_release()['VERSION_CODENAME']
    architecture = read_record(stage / 'base-observed')['architecture']

    with tempfile.TemporaryDirectory(prefix='debian-') as directory:
        scratch = Path(directory)
        sources = scratch / 'sources.list'

        # Permit historical Release dates only on these signed, dated sources.
        sources.write_text(
            ''.join(
                f'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg check-valid-until=no] '
                f'{snapshot_url(archive, timestamp)} {distribution} main\n'
                for (archive, distribution) in (
                    ('debian', suite),
                    ('debian', suite + '-updates'),
                    ('debian-security', suite + '-security'),
                )
            )
        )

        for name in ('lists', 'archives'):
            (scratch / name / 'partial').mkdir(parents=True)

        artifacts.copy_input(input_path=Path('/var/lib/dpkg/status'), captured_path=scratch / 'status')

        # The image's docker-clean hook targets the system archive cache.
        # Only the private lists and archives below belong to this operation.
        configuration = scratch / 'apt.conf'
        configuration.write_text('#clear APT::Update::Post-Invoke;\n')

        arguments = [
            '/usr/bin/apt-get',
            '-c',
            str(configuration),
            '-o',
            f'Dir::Etc::sourcelist={sources}',
            '-o',
            'Dir::Etc::sourceparts=-',
            '-o',
            f'Dir::State::lists={scratch}/lists',
            '-o',
            f'Dir::State::status={scratch}/status',
            '-o',
            f'Dir::Cache::archives={scratch}/archives',
            '-o',
            'APT::Sandbox::User=root',
            '-o',
            'Acquire::Retries=3',
            '-o',
            'Acquire::ForceHash=SHA256',
            '-o',
            'Acquire::Languages=none',
            '-o',
            f'Acquire::https::Proxy={os.environ["https_proxy"]}',
            '-o',
            'APT::Update::Error-Mode=any',
        ]

        subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed APT binary and scoped sources.
            [*arguments, 'update'],
            check=True,
            timeout=300,
        )

        plan = subprocess.run(  # ruffer: ignore[ruff-S603] -- Only declared Debian package names reach APT.
            [
                *arguments,
                '--quiet=2',
                '--print-uris',
                '--download-only',
                '--reinstall',
                '--no-install-recommends',
                '--yes',
                'install',
                *inputs['packages'],
            ],
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            timeout=60,
        ).stdout

    lock = {
        'snapshot': timestamp,
        'base': inputs['base'],
        'architecture': architecture,
        'packages': inputs['packages'],
        'archives': archive_plan(plan, timestamp=timestamp),
    }

    write_record(output, lock)


def archive_plan(plan: str, *, timestamp: str) -> dict[str, dict[str, Any]]:
    """Preserve APT's archive path and the binary version, including Debian epochs."""
    archives = {}

    for (line_number, line) in enumerate(plan.splitlines(), start=1):
        try:
            (url, filename, size, checksum) = shlex.split(line)
            (package, version, package_architecture) = unquote(filename.removesuffix('.deb')).split('_')

            for archive in ('debian', 'debian-security'):
                prefix = snapshot_url(archive, timestamp)

                if url.startswith(prefix):
                    break
            else:
                raise ValueError('Expected a URL in the selected Debian snapshot')

            if not (checksum.startswith('SHA256:') and (package not in archives)):
                raise ValueError(f'Expected one SHA256 selection for {package}={version}')

            archives[package] = {
                'version': version,
                'architecture': package_architecture,
                'archive': archive,
                'path': unquote(url.removeprefix(prefix)),
                'size': int(size),
                'sha256': checksum.removeprefix('SHA256:'),
            }
        except ValueError as error:
            error.add_note(f'Cannot lock Debian packages from {timestamp} at APT plan line {line_number}')
            raise

    return archives


def validate(lock: dict[str, Any], inputs: dict[str, Any], architecture: str) -> None:
    """Reject stale intent and unsafe archive references before any transfer."""
    require_snapshot(lock['snapshot'])

    expected_fields = {'base': inputs['base'], 'packages': inputs['packages'], 'architecture': architecture}

    if 'snapshot' in inputs:
        expected_fields['snapshot'] = inputs['snapshot']

    for (field, expected) in expected_fields.items():
        if not (lock[field] == expected):
            raise ValueError(f'Cannot use Debian lock with {field}={lock[field]!r}, expected {expected!r}. Refresh the lock.')

    archives = lock['archives']

    if not set(inputs['packages']).issubset(archives):
        missing = set(inputs['packages']).difference(archives)

        raise ValueError(f'Cannot use Debian lock missing requested packages {sorted(missing)}')

    for (name, item) in archives.items():
        version = item['version']
        package_architecture = item['architecture']
        filename = f"{name}_{version.split(':')[-1]}_{package_architecture}.deb"

        if not (
            re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', name) and
            re.fullmatch(r'(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*', version) and
            (package_architecture in (architecture, 'all')) and
            (item['archive'] in ('debian', 'debian-security')) and
            re.fullmatch(r'pool/(?:[a-z0-9][a-z0-9+.-]*/)+' + re.escape(filename), item['path']) and
            (type(item['size']) is int) and
            (item['size'] > 0) and
            re.fullmatch(r'[a-f0-9]{64}', item['sha256'])
        ):
            raise ValueError(f'Cannot use Debian lock with invalid archive for {name}={version}. Refresh the lock.')


def archive_url(lock: dict[str, Any], item: dict[str, Any]) -> str:
    """Reconstruct the selected URL without admitting arbitrary origins."""

    return snapshot_url(item['archive'], lock['snapshot']) + item['path']


def verify(path: Path, name: str, item: dict[str, Any], destination: Path | None = None) -> None:
    """Hash the exact bytes used by this operation, bounding any copy by the locked size."""
    expected_size = item['size']
    digest = hashlib.sha256()

    with open_regular_file(path) as stream:
        actual_size = os.fstat(stream.fileno()).st_size

        if not (actual_size == expected_size):
            raise ValueError(f"Cannot use {name}={item['version']} from {path} with {actual_size=}, expected {expected_size} bytes")

        if destination is None:
            digest = hashlib.file_digest(stream, 'sha256')
        else:
            with destination.open('xb') as output:
                remaining = expected_size

                while remaining and (chunk := stream.read(min(1024 * 1024, remaining))):
                    output.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)

                os.fchmod(output.fileno(), 0o644)

    actual_digest = digest.hexdigest()

    if not (actual_digest == item['sha256']):
        raise ValueError(f"Cannot use {name}={item['version']} from {path} with SHA256 {actual_digest}, expected {item['sha256']}")


def cached(stage: Path, *, acquire: bool = False, capture: bool = False) -> None:
    """Select content-addressed objects from the committed lock, including for historical builds."""
    archives = {}
    context = stage / 'os_packages'

    if capture:
        context.mkdir(mode=0o700)

    if (stage / 'os-pool.txt').exists():
        lock = read_record(stage / 'os-packages.lock')

        validate(lock, read_record(stage / 'package.json'), read_record(stage / 'base-observed')['architecture'])
        pool = Path((stage / 'os-pool.txt').read_text().strip())
        missing = []

        for (name, item) in lock['archives'].items():
            filename = item['sha256'] + '.deb'

            try:
                verify(pool / filename, name, item, context / filename if capture else None)
            except (FileNotFoundError, ValueError) as error:
                if not acquire:
                    error.add_note(
                        f"Run make packages/acquire with NETWORK_INTERFACE for {name}={item['version']} from {archive_url(lock, item)}."
                    )

                    raise

                missing.append(name)

            archives[filename] = item['sha256']

        if missing:
            write_record(stage / 'os-packages-missing.json', missing)

    if capture:
        write_record(stage / 'os-archives.json', archives)


def download(stage: Path, scratch: Path) -> None:
    """Stream only missing objects into worker scratch. No APT indexes or pool writes."""
    lock = read_record(stage / 'os-packages.lock')

    for name in read_record(stage / 'os-packages-missing.json'):
        item = lock['archives'][name]
        url = archive_url(lock, item)
        destination = scratch / (item['sha256'] + '.deb')
        deadline = time.monotonic() + 180

        try:
            with open_https(url, timeout=30) as response, destination.open('xb') as stream:
                remaining = item['size']

                while chunk := response.read(min(1024 * 1024, remaining + 1)):
                    if not (time.monotonic() <= deadline):
                        raise TimeoutError('Debian archive transfer exceeded 180 seconds')

                    if not (len(chunk) <= remaining):
                        raise ValueError(f"Archive exceeded the expected {item['size']} bytes")

                    stream.write(chunk)
                    remaining -= len(chunk)

                if remaining:
                    raise ValueError(f"Received {item['size'] - remaining} bytes, expected {item['size']}")
        except (OSError, HTTPException, ValueError) as error:
            error.add_note(f"Cannot acquire {name}={item['version']} from {url}")
            raise


def publish(stage: Path) -> None:
    """Publish verified objects independently. Concurrent publishers select the same bytes."""
    lock = read_record(stage / 'os-packages.lock')
    pool = Path((stage / 'os-pool.txt').read_text().strip())

    pool.mkdir(mode=0o700, parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix='.publish-', dir=pool) as temporary:
        for name in read_record(stage / 'os-packages-missing.json'):
            item = lock['archives'][name]
            filename = item['sha256'] + '.deb'
            staged = Path(temporary) / filename

            try:
                verify(stage / 'scratch' / filename, name, item, staged)
            except (OSError, ValueError) as error:
                error.add_note(f'Cannot publish archive from {archive_url(lock, item)}')
                raise

            staged.replace(pool / filename)
            (stage / 'scratch' / filename).unlink()
