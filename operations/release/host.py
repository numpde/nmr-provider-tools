"""Issue host tools from a clean checkout without publishing an unchanged SDK."""

from tools.container_guard import require_container

require_container()

import argparse
import sys
import tempfile
import tomllib
from pathlib import Path

from build_acquisition_bundle import build as build_acquisition_bundle
from operations.release.qualify import qualify_acquisition_bundle
from sdk_build.core_environment import (
    SDK_TYPE_REQUIREMENTS,
    TYPE_REQUIREMENTS_SOURCE,
    assert_prepared_environment,
    build_source_wheel,
    dependency_inputs,
    digest,
    package_listing,
    read_evidence,
    write_release_inventory,
)


def published_wheel(wheel_directory: Path, host_version: str) -> Path:
    """Reproduce the exact published SDK and metadata before borrowing its proxy."""
    sdk_source = Path('/package')
    sdk_version = tomllib.loads((sdk_source / 'pyproject.toml').read_text())['project']['version']

    if not (tuple(map(int, host_version.split('.'))) > tuple(map(int, sdk_version.split('.')))):
        raise ValueError(f'{host_version=} must follow the published {sdk_version=} for a host-only release')

    build_source_wheel(
        source=sdk_source,
        staged_source=wheel_directory / 'package',
        python=Path(sys.executable),
        output=wheel_directory,
        bundled_sources={SDK_TYPE_REQUIREMENTS: TYPE_REQUIREMENTS_SOURCE},
    )

    wheel = wheel_directory / f'provider_core-{sdk_version}-py3-none-any.whl'
    (_, rebuilt_listing) = package_listing(wheel, sdk_version)
    published_listing = Path('/workspace/simple/provider-core.html')

    if not (published_listing.read_bytes() == rebuilt_listing):
        raise ValueError(
            f'Rebuilt {wheel.name} with sha256={digest(wheel)} differs from {published_listing}. '
            f'Check the committed listing and backend. For SDK changes set the project version to {host_version}.'
        )

    return wheel


def build(output: Path, *, version: str, revision: str) -> dict:
    """Build the archive and versioned record consumed by existing bootstraps."""

    evidence = read_evidence(Path('/environments/evidence.json'))

    assert_prepared_environment(evidence=evidence, role='backend')
    archive = output / f'acquisition-owner-{version}.tar.gz'

    with tempfile.TemporaryDirectory() as temporary:
        wheel = published_wheel(Path(temporary), version)

        acquisition = build_acquisition_bundle(
            wheel_pool=Path('/bootstrap-wheels'),
            archive_path=archive,
            repository_root=Path('/workspace'),
            core_wheel=wheel,
            bootstrap_selection=Path('/environments/acquisition-bootstrap/checked.json'),
            source_revision=revision,
            host_version=version,
        )

        runtime = {'filename': wheel.name, 'sha256': digest(wheel)}

    record = {
        'source_revision': revision,
        'runtime': runtime,
        'dependency_inputs': dependency_inputs(evidence),
        'acquisition_source_files': acquisition['source_files'],
        'acquisition_dependency_inputs': acquisition['dependency_inputs'],
    }

    write_release_inventory(output, version=version, release_files=(archive,), metadata=record)

    return record


def qualify(artifacts: Path, *, version: str, revision: str) -> None:
    """Rebuild independently and exercise the issued archive before sealing any hashes."""

    with tempfile.TemporaryDirectory() as temporary:
        rebuild_directory = Path(temporary)
        record = build(rebuild_directory, version=version, revision=revision)
        expected = {path.name: digest(path) for path in rebuild_directory.iterdir()}
        observed = {path.name: digest(path) for path in artifacts.iterdir()}

        if not (observed == expected):
            raise ValueError(f'Host release differs from its clean rebuild. {observed=} should match {expected=}')

        archive = artifacts / f'acquisition-owner-{version}.tar.gz'

        qualify_acquisition_bundle(archive, rebuild_directory, record['acquisition_source_files'])

        for (name, checksum) in sorted(expected.items()):
            print('QUALIFIED_SHA256', checksum, name, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('action', choices=('build', 'qualify'))
    parser.add_argument('--version', required=True)
    parser.add_argument('--revision', required=True)
    arguments = parser.parse_args()
    operation = build if arguments.action == 'build' else qualify

    operation(Path('/artifacts'), version=arguments.version, revision=arguments.revision)
