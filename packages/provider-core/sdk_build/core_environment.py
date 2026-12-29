"""Build SDK artifacts from prepared environments and checked Tool evidence.

This domain recipe never resolves or installs a runtime dependency graph.
The shared package/build owner supplies complete roles and immutable artifacts.
"""

from tools.container_guard import require_container

require_container()

import argparse
import gzip
import hashlib
import importlib.metadata
import json
import os
import pathlib
import re
import reprlib
import shutil
import stat
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from typing import Any, Final

from tools.adapters.pip_install import build_wheel_command, check_environment_command, hashed_requirement, pip_command
from tools.artifacts import fsync_directory, regular_file
from tools.artifact_metadata import metadata_mismatch

TYPE_REQUIREMENTS_SOURCE: Final = pathlib.Path('/workspace/packages/type-requirements/src/type_requirements.py')
SDK_TYPE_REQUIREMENTS: Final = pathlib.Path('src/provider_core/_type_requirements.py')


def digest(artifact: pathlib.Path) -> str:
    with regular_file(artifact) as artifact_stream:
        return hashlib.file_digest(artifact_stream, 'sha256').hexdigest()


def read_evidence(evidence_file: pathlib.Path) -> dict[str, Any]:
    with regular_file(evidence_file) as evidence_stream:
        return json.load(evidence_stream)


def dependency_inputs(evidence: dict[str, Any]) -> dict[str, Any]:
    """Keep public release provenance portable; no host cache paths escape."""

    return {
        role: {
            'lock_sha256': checked['lock_sha256'],
            'files': {
                entry['filename']: entry['sha256']
                for entry in checked['artifact_entries']
            },
        }
        for (role, checked) in evidence.items()
    }


def issued_constraints_bytes(*, candidate_wheel: pathlib.Path, version: str, checked: dict[str, Any]) -> bytes:
    """Encode SDK constraints from the already checked complete selection."""
    selected = [(entry['package'], entry['version'], entry['sha256']) for entry in checked['artifact_entries']]

    selected.append(('provider-core', version, digest(candidate_wheel)))

    return (
        ''
        .join(
            (hashed_requirement(name, selected_version, checksum).rstrip() + '\n')
            for (name, selected_version, checksum) in sorted(selected)
        )
        .encode()
    )


def assert_prepared_environment(*, evidence: dict[str, Any], role: str) -> None:
    """Check the selected role's installed metadata before touching a candidate."""
    expected = {entry['package']: entry['version'] for entry in evidence[role]['artifact_entries']}
    actual = {name: importlib.metadata.version(name) for name in expected}

    if actual != expected:
        raise ValueError(
            'Prepared environment metadata differs from its checked complete selection: '
            + metadata_mismatch(recorded_metadata=expected, captured_metadata=actual)
        )

    forbidden: set[str] = set()

    if role == 'native':
        forbidden = {entry['package'] for entry in evidence['api']['artifact_entries']} - set(expected)
    elif role == 'api':
        backend = {entry['package'] for entry in evidence['backend']['artifact_entries']}

        forbidden = (
            {
                entry['package']
                for entry in evidence['qualification']['artifact_entries']
            } - set(expected) - backend
        )

    installed = {
        distribution.metadata['Name'].lower().replace('_', '-')
        for distribution in importlib.metadata.distributions()
    }

    leaked = forbidden & installed

    if leaked:
        raise ValueError(f'Prepared {role} environment contains packages from another runtime role: {sorted(leaked)}')


def install_candidate(
    *,
    candidate_wheel: pathlib.Path,
    runtime_root: pathlib.Path,
    prepared_python: pathlib.Path
) -> pathlib.Path:
    """Create only a writable candidate layer over the immutable selected role."""

    subprocess.run(
        [str(prepared_python), '-I', '-B', '-m', 'venv', '--without-pip', '--system-site-packages', str(runtime_root)],
        check=True,
    )

    candidate_python = runtime_root / 'bin/python'

    subprocess.run(
        [*pip_command(candidate_python), 'install', '--no-index', '--no-deps', '--no-cache-dir', str(candidate_wheel)],
        check=True,
    )

    subprocess.run(check_environment_command(candidate_python), check=True)
    distribution = 'nmr-diagnostics' if candidate_wheel.name.startswith('nmr_diagnostics-') else 'provider-core'
    package = distribution.replace('-', '_')

    subprocess.run(
        [
            str(candidate_python),
            '-I',
            '-B',
            '-c',
            'import importlib, pathlib, sys; module=importlib.import_module(sys.argv[1]); '
            'assert pathlib.Path(module.__file__).is_relative_to(sys.prefix)',
            package,
        ],
        check=True,
    )

    return candidate_python


def _excluded_source_roots(source: pathlib.Path) -> set[str]:
    """Keep SDK tooling outside provider-core artifacts and their source inventory."""
    project_name = tomllib.loads((source / 'pyproject.toml').read_text())['project']['name']

    return {'sdk_build'} if project_name == 'provider-core' else set()


def build_source_wheel(
    *,
    source: pathlib.Path,
    staged_source: pathlib.Path,
    python: pathlib.Path,
    output: pathlib.Path,
    bundled_sources: dict[pathlib.Path, pathlib.Path] | None = None,
) -> pathlib.Path:
    """Build from writable scratch, never from a read-only source mount.

    The caller owns staged_source's temporary parent and its cleanup. Returning
    the stage permits a subsequent source-distribution build from the same tree.
    bundled_sources maps package destinations to their canonical source files.
    """

    if not source.is_dir():
        raise ValueError(f"{source=} should be a directory")

    if source.is_symlink():
        raise ValueError(f"{source=} should not be a symlink")

    excluded_roots = _excluded_source_roots(source)

    def excluded_members(directory: str, _names: list[str]) -> set[str]:
        return excluded_roots if pathlib.Path(directory) == source else set()

    for source_entry in source.rglob("*"):
        if source_entry.relative_to(source).parts[0] in excluded_roots:
            continue

        if source_entry.is_symlink():
            raise ValueError(f"{source_entry=} should not be a symlink")

    resolved_staged_source = staged_source.resolve()
    resolved_source = source.resolve()

    if resolved_staged_source.is_relative_to(resolved_source):
        raise ValueError(f"{resolved_staged_source=} should be outside {resolved_source=}")

    shutil.copytree(source, staged_source, ignore=excluded_members)

    for directory in (staged_source, *staged_source.rglob("*")):
        if directory.is_dir():
            directory.chmod(directory.stat().st_mode | stat.S_IWUSR)

    if bundled_sources is not None:
        for (destination, canonical_source) in bundled_sources.items():
            shutil.copy2(canonical_source, staged_source / destination)

    subprocess.run(
        build_wheel_command(python, staged_source=staged_source, output=output),
        check=True,  # Stop if the wheel build fails
        env=os.environ | {"SOURCE_DATE_EPOCH": "315532800"},  # Fix wheel timestamps across rebuilds
    )

    return staged_source


def source_inventory(source: pathlib.Path) -> dict[str, Any]:
    inventory = {}
    excluded_roots = _excluded_source_roots(source)

    for source_entry in sorted(source.rglob("*")):
        if source_entry.relative_to(source).parts[0] in excluded_roots:
            continue

        if source_entry.is_symlink():
            raise ValueError(f"{source_entry=} should not be a symlink")

        if source_entry.is_file():
            inventory[source_entry.relative_to(source).as_posix()] = source_file_identity(source_entry)
        elif not source_entry.is_dir():
            raise ValueError(f"{source_entry=} should be a regular file or directory")

    return inventory


def source_file_identity(source_file: pathlib.Path) -> dict[str, str | int]:
    source_stat = source_file.stat()

    return {
        "sha256": digest(source_file),
        "size": source_stat.st_size,
        "mode": source_stat.st_mode & 0o777,
    }


def normalize_sdist(path: pathlib.Path) -> None:
    """Remove host account metadata and use the same fixed epoch as the wheel."""

    # Keep replacement on the same filesystem, with automatic failure cleanup.
    with tempfile.TemporaryDirectory(prefix="sdist-normalize-", dir=path.parent) as temporary:
        normalized_path = pathlib.Path(temporary) / "archive.tar.gz"

        with (
            tarfile.open(path, "r:gz") as source_archive,
            normalized_path.open("xb") as output,
            gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=315532800) as compressed,
            tarfile.open(fileobj=compressed, mode="w") as normalized_archive,
        ):
            for member in sorted(source_archive.getmembers(), key=lambda member: member.name):
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"{reprlib.repr(member.name)=} should be a regular file or directory; {member.type=}")

                member.uid = member.gid = 0
                member.uname = member.gname = ""
                member.mtime = 315532800
                member.pax_headers = {}

                if member.isfile():
                    with source_archive.extractfile(member) as member_content:
                        normalized_archive.addfile(member, member_content)
                else:
                    normalized_archive.addfile(member)

        normalized_path.replace(path)


def package_listing(
    wheel: pathlib.Path,
    version: str,
    *,
    distribution: str = "provider_core",
    tag: str | None = None
) -> tuple[bytes, bytes]:
    """Derive one release's discovery page and sidecar from its exact wheel."""

    metadata_member = f"{distribution}-{version}.dist-info/METADATA"  # machine-string: Read the versioned wheel's standard metadata member

    with zipfile.ZipFile(wheel) as archive:
        metadata = archive.read(metadata_member)

    release_tag = f"v{version}" if tag is None else tag
    wheel_url = f"https://github.com/numpde/nmr-provider-tools/releases/download/{release_tag}/{wheel.name}"  # machine-string: The listing names the immutable GitHub release wheel URL
    wheel_hash = digest(wheel)
    metadata_hash = hashlib.sha256(metadata).hexdigest()
    link = f'<a href="{wheel_url}#sha256={wheel_hash}" data-core-metadata="sha256={metadata_hash}">{wheel.name}</a>'  # machine-string: Package clients parse the wheel URL and both hashes from this HTML link
    listing = "\n".join(("<!doctype html>", "<html><body>", link, "</body></html>", "")).encode()

    return (metadata, listing)


def build_candidate(
    *,
    source: pathlib.Path,
    output: pathlib.Path,
    builder_python: pathlib.Path,
    environment_evidence: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path, dict[str, Any]]:
    evidence = read_evidence(environment_evidence)

    assert_prepared_environment(evidence=evidence, role='backend')

    if output.is_symlink() or not output.is_dir() or any(output.iterdir()):
        raise ValueError(f'Candidate output must be an existing empty directory: {output}')

    project = tomllib.loads((source / 'pyproject.toml').read_text())['project']
    version = project['version']

    if (
        (project['name'] != 'provider-core') or
        (
            re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:(?:a|b|rc)(0|[1-9][0-9]*))?', version)
            is None
        )
    ):
        raise ValueError(f'Candidate project must identify provider-core and its complete version: {project}')

    with tempfile.TemporaryDirectory(prefix='core-build-') as temporary:
        staged_source = build_source_wheel(
            source=source,
            staged_source=pathlib.Path(temporary) / 'package',
            python=builder_python,
            output=output,
            bundled_sources={SDK_TYPE_REQUIREMENTS: TYPE_REQUIREMENTS_SOURCE},
        )

        subprocess.run(
            [str(builder_python), '-I', '-B', str(pathlib.Path(__file__).with_name('build_sdist.py')), str(output)],
            cwd=staged_source,
            env=os.environ | {'SOURCE_DATE_EPOCH': '315532800'},
            check=True,
        )

    wheel = output / f'provider_core-{version}-py3-none-any.whl'
    sdist = output / f'provider_core-{version}.tar.gz'

    if set(output.iterdir()) != {wheel, sdist}:
        raise ValueError('Candidate build returned an unexpected artifact inventory')

    normalize_sdist(sdist)
    api_constraints = output / f'provider_core-{version}-install.lock'
    native_constraints = output / f'provider_core-{version}-native-install.lock'

    api_constraints.write_bytes(
        issued_constraints_bytes(candidate_wheel=wheel, version=version, checked=evidence['api'])
    )

    native_constraints.write_bytes(
        issued_constraints_bytes(candidate_wheel=wheel, version=version, checked=evidence['native'])
    )

    return (wheel, api_constraints, dependency_inputs(evidence))


def release(
    *,
    source: pathlib.Path,
    output: pathlib.Path,
    revision: str,
    builder_python: pathlib.Path,
    environment_evidence: pathlib.Path,
    bootstrap_selection: pathlib.Path,
    bootstrap_wheels: pathlib.Path,
) -> None:
    from build_acquisition_bundle import build as build_acquisition_bundle

    if re.fullmatch(r'[0-9a-f]{40}', revision) is None:
        raise ValueError('Release source must identify one committed revision')

    version = tomllib.loads((source / 'pyproject.toml').read_text())['project']['version']

    if re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version) is None:
        raise ValueError(f'Release requires a stable version: {version}')

    inventory = source_inventory(source)
    inventory[SDK_TYPE_REQUIREMENTS.as_posix()] = source_file_identity(TYPE_REQUIREMENTS_SOURCE)

    (wheel, api_constraints, dependencies) = build_candidate(
        source=source,
        output=output,
        builder_python=builder_python,
        environment_evidence=environment_evidence
    )

    prefix = f'provider_core-{version}'
    sdist = output / (prefix + '.tar.gz')
    native_constraints = output / (prefix + '-native-install.lock')
    bundle = output / f'acquisition-owner-{version}.tar.gz'

    acquisition = build_acquisition_bundle(
        wheel_pool=bootstrap_wheels,
        archive_path=bundle,
        repository_root=pathlib.Path('/workspace'),
        core_wheel=wheel,
        bootstrap_selection=bootstrap_selection,
        source_revision=revision,
    )

    (metadata, listing) = package_listing(wheel, version)
    sidecar = output / (wheel.name + '.metadata')
    page = output / (prefix + '-simple.html')

    sidecar.write_bytes(metadata)
    page.write_bytes(listing)
    release_files = (wheel, sdist, api_constraints, native_constraints, bundle, sidecar, page)
    write_release_inventory(
        output,
        version=version,
        release_files=release_files,
        metadata={
            'source_revision': revision,
            'dependency_inputs': dependencies,
            'source_files': inventory,
            'acquisition_source_files': acquisition['source_files'],
            'acquisition_dependency_inputs': acquisition['dependency_inputs'],
        },
    )


def write_release_inventory(
    output: pathlib.Path,
    *,
    version: str,
    release_files: tuple[pathlib.Path, ...],
    metadata: dict[str, Any],
) -> None:
    """Retain the filenames read by existing host bootstraps for both release shapes."""
    record = output / f'provider_core-{version}-release.json'
    manifest = output / f'provider_core-{version}-sha256.json'
    hashes = {artifact.name: digest(artifact) for artifact in release_files}

    record.write_text(json.dumps(metadata | {'files': hashes}, sort_keys=True, indent=2) + '\n')
    manifest.write_text(json.dumps(hashes | {record.name: digest(record)}, sort_keys=True, indent=2) + '\n')

    for artifact in (*release_files, record, manifest):
        with regular_file(artifact) as artifact_stream:
            os.fchmod(artifact_stream.fileno(), 0o644)
            os.fsync(artifact_stream.fileno())

    fsync_directory(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('action', choices=('build', 'release'))

    for option in ('source', 'output', 'builder-python', 'environment-evidence'):
        parser.add_argument('--' + option, type=pathlib.Path, required=True)

    parser.add_argument('--revision', required=True)
    parser.add_argument('--bootstrap-selection', type=pathlib.Path)
    parser.add_argument('--bootstrap-wheels', type=pathlib.Path)
    args = parser.parse_args()

    if args.action == 'build':
        build_candidate(
            source=args.source,
            output=args.output,
            builder_python=args.builder_python,
            environment_evidence=args.environment_evidence,
        )
    else:
        if (args.bootstrap_selection is None) or (args.bootstrap_wheels is None):
            parser.error('release requires bootstrap-selection and bootstrap-wheels')

        release(
            source=args.source,
            output=args.output,
            revision=args.revision,
            builder_python=args.builder_python,
            environment_evidence=args.environment_evidence,
            bootstrap_selection=args.bootstrap_selection,
            bootstrap_wheels=args.bootstrap_wheels,
        )


if __name__ == '__main__':
    main()
