"""Qualify immutable SDK artifacts, then exercise each complete installed role.

The shell owns phase ordering and resource retirement. Only its successful
artifacts/installed/installed/installed/installed sequence may call seal.
"""

from tools.container_guard import require_container

require_container()

import argparse
import hashlib
import json
import pathlib
import re
import reprlib
import shutil
import subprocess
import tarfile
import time
import tomllib
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Any, Literal

from tools.artifacts import regular_file
from tools.artifact_metadata import metadata_mismatch
from build_acquisition_bundle import build as build_acquisition_bundle

from sdk_build.core_environment import (
    SDK_TYPE_REQUIREMENTS,
    TYPE_REQUIREMENTS_SOURCE,
    assert_prepared_environment,
    build_candidate,
    digest,
    install_candidate,
    issued_constraints_bytes,
    package_listing,
    read_evidence,
)

from type_requirements import require_type


def artifact_names(version):
    prefix = f"provider_core-{version}"  # machine-string: Release artifact lookup requires the versioned distribution filename prefix
    acquisition_name = f"acquisition-owner-{version}.tar.gz"  # machine-string: The release inventory matches this exact bootstrap archive filename

    return {
        (prefix + suffix)
        for suffix in (
            "-py3-none-any.whl",
            "-py3-none-any.whl.metadata",
            "-simple.html",
            ".tar.gz",
            "-install.lock",
            "-native-install.lock",
            "-release.json",
            "-sha256.json",
        )
    } | {acquisition_name}


def qualify_acquisition_bundle(bundle, scratch, expected_source_files):
    """Validate the pinned source inventory before extracting or importing code."""

    require_type(expected_source_files, dict)

    if not (expected_source_files):
        raise ValueError(f"{expected_source_files=} should be nonempty")

    with tarfile.open(bundle, "r:gz") as archive:
        verified_sources = {}

        for member in archive.getmembers():
            member_name = member.name
            member_path = PurePosixPath(member_name)

            if (
                (not member_name) or
                (not member_path.parts) or
                member_path.is_absolute() or
                (".." in member_path.parts) or
                (member_path.as_posix() != member_name) or
                (not member.isfile())
            ):
                raise ValueError(f"{member_name=} should be a regular file at a canonical relative path within the acquisition archive")

            if not (member_name not in verified_sources):
                raise ValueError(f"{member_name=} should appear only once in the acquisition archive")

            expected_member = expected_source_files.get(member_name)

            require_type(expected_member, dict)

            member_fields = set(expected_member)
            expected_member_fields = {"mode", "sha256", "size"}

            if not (member_fields == expected_member_fields):
                raise ValueError(f"For {member_name=}, {member_fields=} should match {expected_member_fields=}")

            expected_member_size = expected_member["size"]
            expected_member_mode = expected_member["mode"]

            if not (member.size == expected_member_size):
                raise ValueError(f"For {member_name=}, {member.size=} should match {expected_member_size=}")

            if not (member.mode == expected_member_mode):
                raise ValueError(f"For {member_name=}, {member.mode=} should match {expected_member_mode=}")

            with archive.extractfile(member) as reader:
                member_bytes = reader.read()

            member_sha256 = hashlib.sha256(member_bytes).hexdigest()
            expected_member_sha256 = expected_member["sha256"]

            if not (member_sha256 == expected_member_sha256):
                raise ValueError(f"For {member_name=}, {member_sha256=} should match {expected_member_sha256=}")

            verified_sources[member_name] = member_bytes

    if not (verified_sources.keys() == expected_source_files.keys()):
        missing_members = sorted(expected_source_files.keys() - verified_sources.keys(), key=repr)
        unexpected_members = sorted(verified_sources.keys() - expected_source_files.keys())

        raise ValueError(f"Acquisition archive members should match the source inventory, but {missing_members=} and {unexpected_members=}")

    for member_name in verified_sources:
        for parent_path in PurePosixPath(member_name).parents:
            parent_name = parent_path.as_posix()

            if not (parent_name not in verified_sources):
                raise ValueError(f"{parent_name=} should be a directory for {member_name=}, but it is an archive file")

    destination = scratch / "acquisition-source"

    destination.mkdir()

    for (name, member_bytes) in verified_sources.items():
        extracted_file = destination / name

        extracted_file.parent.mkdir(parents=True, exist_ok=True)

        with extracted_file.open("xb") as output:
            output.write(member_bytes)

    subprocess.run(
        [
            "bash",  # Parse the owner with its actual shell
            "-n",  # Check shell syntax without executing the owner
            str(destination / "acquisition_tool/owner.sh"),  # Read the extracted owner script
        ],
        check=True,  # Reject a bundle whose owner cannot be parsed
    )

    subprocess.run(
        [
            "python3",  # Use the qualification container's base interpreter
            "-I",  # Ignore PYTHON* settings and the user site
            "-S",  # Skip installed dependencies
            "-B",  # Keep bytecode out of the extracted tree
            str(destination / "acquisition_tool/source_update.py"),  # Run the issued source verifier
            "verify",  # Compare the extracted files with their manifest
            "--source-dir",  # Select the tree to check
            str(destination),  # Verify the actual extraction
        ],
        check=True,  # Reject any manifest or source mismatch
    )

    proxy_tests = pathlib.Path(__file__).resolve().parents[2] / "tests/acquisition_network"

    subprocess.run(
        [
            "python3",
            "-I",
            "-S",
            "-B",
            "-c",
            "import sys, unittest; sys.path[:0] = sys.argv[1:]; unittest.main(module='test_upstream_proxy', argv=['unittest'])",
            str(destination),
            str(proxy_tests),
        ],
        check=True,
    )

    cold_import_check = (
        pathlib.Path(__file__).resolve().parents[2] / "packages/acquisition/build/acquisition_import_check.py"
    )

    subprocess.run(
        [
            "python3",  # Use the qualification container's base interpreter
            "-I",  # Ignore PYTHON* settings and the user site
            "-S",  # Exclude site packages from the import check
            "-B",  # Keep bytecode out of the extracted tree
            str(cold_import_check),  # Test the acquisition modules' import closure
            str(destination),  # Supply the extracted bundle as the only added import root
        ],
        check=True,  # Reject imports that need an unbundled dependency
    )

    subprocess.run(
        [
            "python3",  # Use the qualification container's base interpreter
            "-I",  # Ignore PYTHON* settings and the user site
            "-S",  # Exclude site packages from the CLI check
            "-B",  # Keep bytecode out of the extracted tree
            str(destination / "acquisition_tool/identity_main.py"),  # Load the issued identity CLI
            "--help",  # Exercise startup without contacting Docker
        ],
        check=True,  # Reject an identity CLI that cannot start
        stdout=subprocess.DEVNULL,  # Keep successful help text out of the release log
    )


def unpack_source(archive, destination, version, *, distribution="provider_core"):
    """Admit the complete tar inventory before creating any extracted file."""
    expected_source_root = f"{distribution}-{version}"  # machine-string: Source archive admission requires this exact distribution root directory

    with tarfile.open(archive, "r:gz") as source_archive:
        members = source_archive.getmembers()
        member_names = set()

        for member in members:
            member_path = PurePosixPath(member.name)

            if not (member.name not in member_names):
                raise ValueError(f"{archive=}: {reprlib.repr(member.name)=} should appear only once")

            if not (
                (member.name) and
                (member_path.parts) and  # Path('.') has no distribution-root component
                (not member_path.is_absolute()) and  # Extraction remains below its destination
                (".." not in member_path.parts) and  # Parent traversal cannot escape that destination
                (member_path.as_posix() == member.name) and  # Reject aliases normalized by the path parser
                (member_path.parts[0] == expected_source_root)  # Keep one issued distribution root
            ):
                raise ValueError(
                    f"{archive=}: {reprlib.repr(member.name)=} should be a canonical relative path "
                    f"under {expected_source_root=}"
                )

            if not (member.isfile() or member.isdir()):
                raise ValueError(f"{archive=}: {reprlib.repr(member.name)=} has {member.type=}; expected a regular file or directory")

            if not ((shared_write_bits := member.mode & 0o022) == 0):
                raise ValueError(f"{archive=}: {reprlib.repr(member.name)=} has {shared_write_bits=:#o}; should be zero")

            member_names.add(member.name)

        for member in members:
            extracted_path = destination / member.name

            if member.isdir():
                extracted_path.mkdir(parents=True, exist_ok=True)
            else:
                extracted_path.parent.mkdir(parents=True, exist_ok=True)

                with source_archive.extractfile(member) as reader, extracted_path.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)

                extracted_path.chmod(member.mode & 0o777)

    return destination / expected_source_root


def source_payload(source, source_inventory):
    require_type(source_inventory, dict)

    if not (source_inventory):
        raise ValueError(f"{source_inventory=} should be nonempty")

    expected_metadata_names = {"README.md", "MANIFEST.in", "pyproject.toml"}
    expected_source_prefixes = ("src/provider_core/", "tests/")
    expected_source_member_fields = {"sha256", "size", "mode"}

    for (source_member_name, source_member_metadata) in source_inventory.items():
        source_member_path = PurePosixPath(source_member_name)

        if (
            source_member_path.is_absolute() or
            (".." in source_member_path.parts) or
            (source_member_path.as_posix() != source_member_name) or
            (
                not (
                    (source_member_name in expected_metadata_names) or
                    source_member_name.startswith(expected_source_prefixes)
                )
            )
        ):
            raise ValueError(
                f"{reprlib.repr(source_member_name)=} should be a canonical relative path "
                f"in {expected_metadata_names=} or under {expected_source_prefixes=}"
            )

        require_type(source_member_metadata, dict)
        source_member_fields = set(source_member_metadata)

        if source_member_fields != expected_source_member_fields:
            raise ValueError(f"{reprlib.repr(source_member_name)=}: {reprlib.repr(source_member_fields)=} ≠ {expected_source_member_fields=}")

        source_file = source / source_member_name

        if not source_file.is_file():
            raise ValueError(f"{source_file=} should be a regular file")

        source_sha256 = digest(source_file)
        expected_sha256 = source_member_metadata["sha256"]

        if not (source_sha256 == expected_sha256):
            raise ValueError(f"{source_file=}: {source_sha256=} should match {expected_sha256=}")

        source_stat = source_file.stat()
        source_size_bytes = source_stat.st_size
        expected_size_bytes = source_member_metadata["size"]

        if not (source_size_bytes == expected_size_bytes):
            raise ValueError(f"{source_file=}: {source_size_bytes=} should match {expected_size_bytes=}")

        source_mode = source_stat.st_mode & 0o777
        expected_mode = source_member_metadata["mode"]

        if not (source_mode == expected_mode):
            raise ValueError(f"{source_file=}: {source_mode=} should match {expected_mode=}")

    generated_metadata_files = {"PKG-INFO", "setup.cfg"} | {
        ("src/provider_core.egg-info/" + name)
        for name in (
            "PKG-INFO",
            "SOURCES.txt",
            "dependency_links.txt",
            "requires.txt",
            "top_level.txt",
        )
    }

    observed_files = {
        source_member_path.relative_to(source).as_posix()
        for source_member_path in source.rglob("*")
        if source_member_path.is_file()
    }

    expected_source_files = set(source_inventory) | generated_metadata_files

    if observed_files != expected_source_files:
        missing_source_files = sorted(expected_source_files - observed_files)
        unexpected_source_files = sorted(observed_files - expected_source_files)

        raise ValueError(f"{reprlib.repr(missing_source_files)=} and {reprlib.repr(unexpected_source_files)=} should be empty")

    return {
        source_member_name.removeprefix("src/"): (source / source_member_name).read_bytes()
        for source_member_name in source_inventory
        if source_member_name.startswith("src/provider_core/")
    }


def wheel_payload(wheel, expected_source_payload, version):
    """Compare runtime wheel bytes with the captured source projection."""

    with zipfile.ZipFile(wheel) as archive:
        archive_members = archive.namelist()
        metadata_prefix = f"provider_core-{version}.dist-info/"  # machine-string: Wheel member admission matches the versioned dist-info directory path

        if not (len(archive_members) == len(set(archive_members))):
            wheel_member_counts = Counter(archive_members)
            extra_wheel_member_occurrences = wheel_member_counts - Counter(wheel_member_counts.keys())

            raise ValueError(f"{wheel=}: {reprlib.repr(extra_wheel_member_occurrences)=} should be empty")

        unexpected_wheel_member = next(
            (
                member_name
                for member_name in archive_members
                if (not member_name.startswith(metadata_prefix)) and (member_name not in expected_source_payload)
            ),
            None,
        )

        if not (unexpected_wheel_member is None):
            raise ValueError(f"{wheel=}: {reprlib.repr(unexpected_wheel_member)=} should be absent")

        wheel_files = {name: archive.read(name) for name in archive_members if not name.startswith(metadata_prefix)}

        missing_wheel_members = expected_source_payload.keys() - wheel_files.keys()

        if not (len(missing_wheel_members) == 0):
            missing_wheel_member_count = len(missing_wheel_members)
            missing_wheel_member = min(missing_wheel_members)

            raise ValueError(
                f"Cannot qualify {wheel=}: runtime payload is incomplete; "
                f"{missing_wheel_member_count=}, first {missing_wheel_member=}"
            )

        for (wheel_member_name, source_member_bytes) in expected_source_payload.items():
            wheel_member_bytes = wheel_files[wheel_member_name]

            if wheel_member_bytes != source_member_bytes:
                wheel_member_sha256 = hashlib.sha256(wheel_member_bytes).hexdigest()
                source_member_sha256 = hashlib.sha256(source_member_bytes).hexdigest()

                raise ValueError(
                    f"Cannot qualify {wheel=}: {wheel_member_name=} differs from captured source; "
                    f"{wheel_member_sha256=} != {source_member_sha256=}"
                )

        return {
            name.removeprefix(metadata_prefix): archive.read(name)
            for name in archive_members
            if (name.startswith(metadata_prefix)) and (not name.endswith("/RECORD"))
        }


def check_package_listing(wheel, version):
    """Check discovery artifacts against the exact released wheel."""

    (metadata, listing) = package_listing(wheel, version)
    sidecar = wheel.with_name(wheel.name + ".metadata")
    page = wheel.with_name("provider_core-" + version + "-simple.html")

    for (listing_artifact, expected_bytes) in ((sidecar, metadata), (page, listing)):
        if not (listing_artifact.read_bytes() == expected_bytes):
            raise ValueError(f"Cannot check package listing: {listing_artifact=} does not describe the exact released {wheel=}")


@contextmanager
def timed_phase(name):
    """Report wall time even when a release phase fails or is interrupted."""
    started = time.monotonic()
    status = "failed"

    print(f"PHASE_START {name}", flush=True)

    try:
        yield
        status = "passed"
    finally:
        print(f"PHASE_TIME {name} status={status} seconds={time.monotonic() - started:.3f}", flush=True)


def qualify_installed(
    *,
    wheel: pathlib.Path,
    source: pathlib.Path,
    root: pathlib.Path,
    prepared_python: pathlib.Path,
    suites: tuple[str, ...],
) -> None:
    runtime_python = install_candidate(
        candidate_wheel=wheel,
        runtime_root=root / 'environment',
        prepared_python=prepared_python
    )

    test_root = root / "run"

    shutil.copytree(source / "tests", test_root / "tests")

    # The candidate's SDK wrapper uses the same captured engine as provider tests.
    shutil.copyfile(pathlib.Path(__file__).resolve().parents[2] / "host/hub/test_suite.py", test_root / "test_suite.py")

    for suite in suites:
        selected_python = runtime_python

        test_command = [
            str(selected_python),  # Use the environment containing the candidate wheel
            "-I",  # Ignore PYTHON* settings and the user site
            "-B",  # Keep bytecode out of the staged suite
            str(test_root / "tests/run_suite.py"),  # Run the tests issued in the source distribution
            suite,  # Select the qualification suite for this install
            "test*.py",  # Run the full suite without a filename filter
        ]

        with timed_phase(f"{root.name}/suite/{suite}"):
            test_process = subprocess.run(
                test_command,  # Run the installed SDK qualification suite
                cwd=test_root,  # Resolve fixtures relative to the staged suite
            )

            if test_process.returncode:
                raise SystemExit(
                    f"Cannot qualify installed provider-core: {suite=}, {test_process.returncode=}. "
                    f"See the suite diagnostic above "
                    f"and the retained release-test.log."
                )


def artifacts_phase(
    *,
    artifacts: pathlib.Path,
    revision: str,
    builder_python: pathlib.Path,
    environment_evidence: pathlib.Path,
    bootstrap_selection: pathlib.Path,
    bootstrap_wheels: pathlib.Path,
    output: pathlib.Path,
) -> None:
    evidence = read_evidence(environment_evidence)

    assert_prepared_environment(evidence=evidence, role='backend')
    output.mkdir(parents=True)
    scratch = output

    for artifact in artifacts.iterdir():
        with regular_file(artifact):
            pass

    captured_wheels = list(artifacts.glob("*.whl"))
    expected_wheel_count = 1

    if len(captured_wheels) != expected_wheel_count:
        raise ValueError(f"{artifacts=}: {len(captured_wheels)=} ≠ {expected_wheel_count=}")

    expected_wheel_name_pattern = (
        r"provider_core-((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))-py3-none-any.whl"
    )

    wheel_filename = re.fullmatch(
        expected_wheel_name_pattern,
        captured_wheels[0].name,
    )

    if wheel_filename is None:
        raise ValueError(f"{captured_wheels[0].name=} should match {expected_wheel_name_pattern=}")

    release_version = wheel_filename[1]
    artifact_prefix = f"provider_core-{release_version}"  # machine-string: Release wheel and source filenames share this exact versioned distribution prefix

    observed_artifact_names = {artifact.name for artifact in artifacts.iterdir()}
    expected_artifact_names = artifact_names(release_version)

    if observed_artifact_names != expected_artifact_names:
        missing_artifact_names = expected_artifact_names - observed_artifact_names
        unexpected_artifact_names = observed_artifact_names - expected_artifact_names

        raise ValueError(
            f"{artifacts=}: {reprlib.repr(missing_artifact_names)=} and "
            f"{reprlib.repr(unexpected_artifact_names)=} should be empty"
        )

    checksum_manifest_path = artifacts / (artifact_prefix + "-sha256.json")
    original_manifest_digest = digest(checksum_manifest_path)
    recorded_hashes = json.loads(checksum_manifest_path.read_text())

    observed_hashes = {
        artifact.name: digest(artifact)
        for artifact in artifacts.iterdir()
        if not artifact.name.endswith("-sha256.json")
    }

    if recorded_hashes != observed_hashes:
        raise ValueError(
            f"{checksum_manifest_path=}: "
            + metadata_mismatch(
                recorded_metadata=recorded_hashes,
                captured_metadata=observed_hashes,
            )
        )

    release_record_path = artifacts / (artifact_prefix + "-release.json")
    release_record = json.loads(release_record_path.read_text())

    if release_record["source_revision"] != revision:
        raise ValueError(f"{release_record_path=}: {reprlib.repr(release_record['source_revision'])=} ≠ {reprlib.repr(revision)=}")

    recorded_artifact_files = release_record["files"]

    captured_artifact_files = {
        name: checksum
        for (name, checksum) in observed_hashes.items()
        if not name.endswith("-release.json")
    }

    if recorded_artifact_files != captured_artifact_files:
        raise ValueError(
            f"{release_record_path=}: "
            + metadata_mismatch(
                recorded_metadata=recorded_artifact_files,
                captured_metadata=captured_artifact_files,
            )
        )

    acquisition_bundle = (
        artifacts / f"acquisition-owner-{release_version}.tar.gz"
    )  # machine-string: Release qualification opens this exact published bootstrap archive

    rebuilt_acquisition_bundle = scratch / acquisition_bundle.name

    acquisition_record = build_acquisition_bundle(
        wheel_pool=bootstrap_wheels,
        archive_path=rebuilt_acquisition_bundle,
        repository_root=pathlib.Path("/workspace"),
        core_wheel=captured_wheels[0],
        bootstrap_selection=bootstrap_selection,
        source_revision=revision,
    )

    issued_acquisition_bytes = acquisition_bundle.read_bytes()
    rebuilt_acquisition_bytes = rebuilt_acquisition_bundle.read_bytes()

    if issued_acquisition_bytes != rebuilt_acquisition_bytes:
        issued_acquisition_sha256 = hashlib.sha256(issued_acquisition_bytes).hexdigest()
        rebuilt_acquisition_sha256 = hashlib.sha256(rebuilt_acquisition_bytes).hexdigest()

        raise ValueError(f"{acquisition_bundle=}: {issued_acquisition_sha256=} ≠ {rebuilt_acquisition_sha256=}")

    del issued_acquisition_bytes, rebuilt_acquisition_bytes

    if release_record["acquisition_source_files"] != acquisition_record["source_files"]:
        raise ValueError(
            f"{release_record_path=}: "
            + metadata_mismatch(
                recorded_metadata=release_record["acquisition_source_files"],
                captured_metadata=acquisition_record["source_files"],
            )
        )

    if release_record["acquisition_dependency_inputs"] != acquisition_record["dependency_inputs"]:
        raise ValueError(
            f"{release_record_path=}: "
            + metadata_mismatch(
                recorded_metadata=release_record["acquisition_dependency_inputs"],
                captured_metadata=acquisition_record["dependency_inputs"],
            )
        )

    qualify_acquisition_bundle(acquisition_bundle, scratch, acquisition_record["source_files"])

    extracted_source = unpack_source(
        artifacts / (artifact_prefix + ".tar.gz"),
        scratch / "source",
        release_version,
    )

    source_project = tomllib.loads((extracted_source / "pyproject.toml").read_text())

    expected_project_name = "provider-core"

    if source_project["project"]["name"] != expected_project_name:
        raise ValueError(f"{reprlib.repr(source_project['project']['name'])=} ≠ {expected_project_name=}")

    if source_project["project"]["version"] != release_version:
        raise ValueError(f"{reprlib.repr(source_project['project']['version'])=} ≠ {release_version=}")

    source_python_files = source_payload(extracted_source, release_record["source_files"])

    sdist_requirements_source = extracted_source / SDK_TYPE_REQUIREMENTS
    sdist_requirements_bytes = sdist_requirements_source.read_bytes()
    captured_requirements_bytes = TYPE_REQUIREMENTS_SOURCE.read_bytes()

    if sdist_requirements_bytes != captured_requirements_bytes:
        sdist_requirements_sha256 = hashlib.sha256(sdist_requirements_bytes).hexdigest()
        captured_requirements_sha256 = hashlib.sha256(captured_requirements_bytes).hexdigest()

        raise ValueError(f"{sdist_requirements_source=}: {sdist_requirements_sha256=} ≠ {captured_requirements_sha256=}")

    del sdist_requirements_bytes, captured_requirements_bytes

    original_wheel_metadata = wheel_payload(captured_wheels[0], source_python_files, release_version)

    check_package_listing(captured_wheels[0], release_version)

    runtime_install_lock = artifacts / (artifact_prefix + "-install.lock")

    if runtime_install_lock.read_bytes() != issued_constraints_bytes(
        candidate_wheel=captured_wheels[0],
        version=release_version,
        checked=evidence['api']
    ):
        raise ValueError('Issued API constraints differ from the checked complete API selection and candidate wheel')

    native_install_lock = artifacts / (artifact_prefix + '-native-install.lock')

    if native_install_lock.read_bytes() != issued_constraints_bytes(
        candidate_wheel=captured_wheels[0],
        version=release_version,
        checked=evidence['native']
    ):
        raise ValueError('Issued native constraints differ from the checked complete native selection and candidate wheel')

    rebuild_output = scratch / "rebuilt"

    rebuild_output.mkdir()

    with timed_phase("source-rebuild"):
        (rebuilt_wheel, _rebuilt_lock, rebuilt_dependency_inputs) = build_candidate(
            source=extracted_source,
            output=rebuild_output,
            builder_python=builder_python,
            environment_evidence=environment_evidence,
        )

    if rebuilt_dependency_inputs != release_record["dependency_inputs"]:
        raise ValueError(
            f"{release_record_path=}: "
            + metadata_mismatch(
                recorded_metadata=release_record["dependency_inputs"],
                captured_metadata=rebuilt_dependency_inputs,
            )
        )

    rebuilt_wheel_metadata = wheel_payload(rebuilt_wheel, source_python_files, release_version)

    if rebuilt_wheel_metadata != original_wheel_metadata:
        raise ValueError(
            f"{rebuilt_wheel=}: "
            + metadata_mismatch(
                recorded_metadata=rebuilt_wheel_metadata,
                captured_metadata=original_wheel_metadata,
            )
        )

    final_manifest_digest = digest(checksum_manifest_path)

    if final_manifest_digest != original_manifest_digest:
        raise ValueError(f"{checksum_manifest_path=}: {final_manifest_digest=} ≠ {original_manifest_digest=}")

    final_artifact_hashes = {
        artifact.name: digest(artifact)
        for artifact in artifacts.iterdir()
        if not artifact.name.endswith("-sha256.json")
    }

    if final_artifact_hashes != observed_hashes:
        raise ValueError(
            f"{artifacts=}: "
            + metadata_mismatch(
                recorded_metadata=final_artifact_hashes,
                captured_metadata=observed_hashes,
            )
        )

    (output / 'artifact-proof.json').write_text(
        json.dumps(
            {
                'version': release_version,
                'revision': revision,
                'source': str(extracted_source.relative_to(output)),
                'rebuilt_wheel': str(rebuilt_wheel.relative_to(output)),
                'manifest_sha256': original_manifest_digest,
                'hashes': observed_hashes | {checksum_manifest_path.name: original_manifest_digest},
            },
            sort_keys=True,
            indent=2,
        )
        + '\n'
    )


def proof_inputs(*, artifacts: pathlib.Path, proof: pathlib.Path) -> dict[str, Any]:
    record = json.loads((proof / 'artifact-proof.json').read_text())
    actual = {artifact.name: digest(artifact) for artifact in artifacts.iterdir()}

    if actual != record['hashes']:
        raise ValueError('SDK artifacts changed after their independent artifact proof')

    return record


def installed_phase(
    *,
    artifacts: pathlib.Path,
    proof: pathlib.Path,
    candidate: Literal['original', 'rebuilt'],
    role: Literal['api', 'native', 'qualification'],
    prepared_python: pathlib.Path,
    environment_evidence: pathlib.Path,
    runtime_root: pathlib.Path,
) -> None:
    record = proof_inputs(artifacts=artifacts, proof=proof)

    assert_prepared_environment(evidence=read_evidence(environment_evidence), role=role)

    if (candidate == 'rebuilt') and (role != 'api'):
        raise ValueError('The independent rebuilt-wheel installed proof uses the complete API environment')

    wheel = (
        (artifacts / f"provider_core-{record['version']}-py3-none-any.whl")
        if candidate == 'original'
        else proof / record['rebuilt_wheel']
    )

    suites = ('unit', 'integration') if role == 'qualification' else ('native',) if role == 'native' else ('contract',)

    runtime_root.mkdir(parents=True)

    qualify_installed(
        wheel=wheel,
        source=proof / record['source'],
        root=runtime_root,
        prepared_python=prepared_python,
        suites=suites
    )


def seal(*, artifacts: pathlib.Path, proof: pathlib.Path) -> None:
    record = proof_inputs(artifacts=artifacts, proof=proof)

    for (name, checksum) in sorted(record['hashes'].items()):
        print('QUALIFIED_SHA256', checksum, name, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('action', choices=('artifacts', 'installed', 'seal'))
    parser.add_argument('--artifacts', required=True, type=pathlib.Path)
    parser.add_argument('--revision')

    for option in (
        'builder-python',
        'environment-evidence',
        'bootstrap-selection',
        'bootstrap-wheels',
        'output',
        'proof',
        'prepared-python',
        'runtime-root',
    ):
        parser.add_argument('--' + option, type=pathlib.Path)

    parser.add_argument('--candidate', choices=('original', 'rebuilt'))
    parser.add_argument('--role', choices=('api', 'native', 'qualification'))
    args = parser.parse_args()

    with timed_phase('qualification-' + args.action):
        if args.action == 'artifacts':
            artifacts_phase(
                artifacts=args.artifacts,
                revision=args.revision,
                builder_python=args.builder_python,
                environment_evidence=args.environment_evidence,
                bootstrap_selection=args.bootstrap_selection,
                bootstrap_wheels=args.bootstrap_wheels,
                output=args.output,
            )
        elif args.action == 'installed':
            installed_phase(
                artifacts=args.artifacts,
                proof=args.proof,
                candidate=args.candidate,
                role=args.role,
                prepared_python=args.prepared_python,
                environment_evidence=args.environment_evidence,
                runtime_root=args.runtime_root,
            )
        else:
            seal(artifacts=args.artifacts, proof=args.proof)


if __name__ == '__main__':
    main()
