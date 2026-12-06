"""Install or explicitly replace a consumer's checked-in acquisition source.

Only standard-library code runs before package acquisition. The old, reviewed
updater checks the old snapshot and authenticates incoming archive bytes before
reading candidate metadata. Builds never call the network update implicitly.
Source maintenance requires quiescent readers; a directory exchange cannot
retire processes that already hold source files open.
"""

import argparse
from collections import Counter
from collections.abc import Iterable, Iterator
import ctypes
import hashlib
import io
import json
import os
import pathlib
from pathlib import PurePosixPath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
from typing import TypedDict

if __name__ == "__main__":
    # Issued bundles keep the helper at their root
    # Direct isolated execution must expose that root before importing it
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from type_requirements import require_type


class PayloadFileMetadata(TypedDict):
    """Size, mode and digest recorded for one acquisition payload file."""

    sha256: str
    size: int
    mode: int


class AcquisitionManifest(TypedDict):
    """The manifest shape validated by read_manifest before its callers use it."""

    release_version: str
    source_revision: str
    payload_files: dict[str, PayloadFileMetadata]
    dependency_inputs: dict[str, str]


class ReleasePin(TypedDict):
    """One release's download identity and independently verifiable installed inventory."""

    version: str
    archive_sha256: str
    manifest_sha256: str


def _version(release_version: object) -> bool:
    return (
        (type(release_version) is str) and
        (
            re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", release_version) is not None
        )
    )


def is_checksum(candidate_checksum: object) -> bool:
    """Recognize the SHA-256 spelling used by release pins and inventories."""

    return (type(candidate_checksum) is str) and (re.fullmatch(r"[0-9a-f]{64}", candidate_checksum) is not None)


def read_pin(release_pin_path: pathlib.Path) -> ReleasePin:
    """Read the consumer's expected release; downloads never rewrite this pin."""
    (pin_bytes, _) = _regular_bytes(pathlib.Path(release_pin_path))
    release_pin = json.loads(pin_bytes)

    require_type(release_pin, dict, error_factory=lambda diagnostic: TypeError(f"{release_pin_path=}; " + diagnostic))

    if not (set(release_pin) == {"version", "archive_sha256", "manifest_sha256"}):
        raise ValueError(
            f"Cannot read tooling release pin {release_pin_path}: require exactly "
            f"version, archive_sha256 and manifest_sha256; received fields {sorted(release_pin)!r}."
        )

    release_version = release_pin["version"]

    if not _version(release_version):
        raise ValueError(f"Acquisition {release_pin_path=}: {release_version=} must be X.Y.Z in ASCII digits without leading zeroes")

    for digest_field in ("archive_sha256", "manifest_sha256"):
        if not is_checksum(release_pin[digest_field]):
            raise ValueError(
                f"Cannot read tooling release pin {release_pin_path}: "
                f"{digest_field} must have 64 lowercase hexadecimal characters."
            )

    return release_pin


def _relative_name(acquisition_path):
    require_type(acquisition_path, str)

    if (not acquisition_path) or ("\0" in acquisition_path):
        raise ValueError(f"Acquisition path must be nonempty and contain no nulls: {acquisition_path=}")

    posix_path = PurePosixPath(acquisition_path)

    is_canonical_relative_path = (
        bool(posix_path.parts) and
        (not posix_path.is_absolute()) and
        (".." not in posix_path.parts) and
        (posix_path.as_posix() == acquisition_path)
    )

    if not is_canonical_relative_path:
        raise ValueError(f"Acquisition path is not canonical and relative: {acquisition_path=}")

    return posix_path


def read_manifest(
    manifest_json: str | bytes | bytearray,
    *,
    expected_sha256: str | None = None,
) -> AcquisitionManifest:
    """Admit the recorded inventory, excluding only the manifest's own bytes."""

    # Authenticate the inventory before interpreting any of its claimed files.
    if expected_sha256 is not None:
        manifest_bytes = manifest_json.encode('utf-8') if isinstance(manifest_json, str) else manifest_json
        observed_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

        if not (observed_sha256 == expected_sha256):
            raise ValueError(f"Cannot admit tooling manifest: SHA-256 {observed_sha256} does not match the pinned {expected_sha256}.")

    manifest = json.loads(manifest_json)

    require_type(manifest, dict)

    required_manifest_fields = {
        "release_version",
        "source_revision",
        "payload_files",
        "dependency_inputs",
    }

    missing_manifest_fields = sorted(required_manifest_fields - set(manifest))
    unexpected_manifest_fields = sorted(set(manifest) - required_manifest_fields)

    if missing_manifest_fields or unexpected_manifest_fields:
        raise ValueError(f"Acquisition manifest {missing_manifest_fields=}; {unexpected_manifest_fields=}")

    manifest_release_version = manifest["release_version"]

    if not _version(manifest_release_version):
        raise ValueError(f"Acquisition manifest {manifest_release_version=} must be X.Y.Z in ASCII digits without leading zeroes")

    require_type((manifest_source_revision := manifest["source_revision"]), str)

    if not re.fullmatch(r"[0-9a-f]{40}", manifest_source_revision):
        raise ValueError(f"Acquisition manifest revision must be 40 lowercase hexadecimal characters: {manifest_source_revision=}")

    payload_files = manifest["payload_files"]

    require_type(payload_files, dict)

    if not payload_files:
        raise ValueError(f"{payload_files=} should be nonempty")

    if "acquisition-manifest.json" in payload_files:
        raise ValueError(f"{'acquisition-manifest.json' in payload_files=} should be False")

    for (acquisition_rel_path, entry) in payload_files.items():
        inventory_path = _relative_name(acquisition_rel_path)

        for parent in inventory_path.parents:
            if parent.as_posix() in payload_files:
                raise ValueError(f"Acquisition {acquisition_rel_path=} has an inventoried {parent=}")

        require_type(
            entry,
            dict,
            error_factory=lambda diagnostic, acquisition_rel_path=acquisition_rel_path: TypeError(
                f"{acquisition_rel_path=}; " + diagnostic
            ),
        )

        if set(entry) != {"sha256", "size", "mode"}:
            raise ValueError(f"Acquisition {acquisition_rel_path=}: metadata must contain exactly sha256, size and mode; {sorted(entry)=}")

        if not is_checksum(entry["sha256"]):
            raise ValueError(f"Acquisition {acquisition_rel_path=}: sha256 must have 64 lowercase hexadecimal characters")

        require_type(
            (entry_size := entry["size"]),
            int,
            error_factory=lambda diagnostic, acquisition_rel_path=acquisition_rel_path: TypeError(
                f"{acquisition_rel_path=}; " + diagnostic
            ),
        )

        if not (0 <= entry["size"]):
            raise ValueError(f"Acquisition {acquisition_rel_path=}: {entry_size=} must be nonnegative")

        require_type(
            (entry_mode := entry["mode"]),
            int,
            error_factory=lambda diagnostic, acquisition_rel_path=acquisition_rel_path: TypeError(
                f"{acquisition_rel_path=}; " + diagnostic
            ),
        )

        if not (entry["mode"] in (0o644, 0o755)):
            raise ValueError(f"Acquisition {acquisition_rel_path=}: {entry_mode=:o} (octal); JSON mode must be 420 or 493")

    dependencies = manifest["dependency_inputs"]

    require_type(dependencies, dict)

    for (dependency_name, dependency_sha256) in dependencies.items():
        require_type(dependency_name, str)

        require_type(
            dependency_sha256,
            str,
            error_factory=lambda diagnostic, dependency_name=dependency_name: TypeError(
                f"{dependency_name=}; " + diagnostic
            ),
        )

        if not dependency_name:
            raise ValueError(f"Acquisition dependency name must be nonempty: {dependency_name=}")

        if not is_checksum(dependency_sha256):
            raise ValueError(f"Acquisition {dependency_name=}: {dependency_sha256=} must be a lowercase SHA-256 digest")

    return manifest


def _regular_bytes(acquisition_input_path):
    """Read one opened regular file, without following links or blocking on a FIFO."""
    descriptor = os.open(acquisition_input_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)

    try:
        metadata = os.fstat(descriptor)

        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"Cannot read {acquisition_input_path=}: require a regular file")

        with os.fdopen(descriptor, "rb", closefd=False) as acquisition_file:
            return (acquisition_file.read(), metadata)
    finally:
        os.close(descriptor)


def _check_bytes(acquisition_rel_path, content, entry):
    actual_size = len(content)
    release_size = entry["size"]

    if actual_size != release_size:
        raise ValueError(f"Acquisition {acquisition_rel_path=}: {actual_size=} ≠ {release_size=}")

    actual_sha256 = hashlib.sha256(content).hexdigest()
    release_sha256 = entry["sha256"]

    if actual_sha256 != release_sha256:
        raise ValueError(f"Acquisition {acquisition_rel_path=}: {actual_sha256=} ≠ {release_sha256=}")


def _raise_walk_error(error: OSError) -> None:
    """Preserve a directory scan failure instead of reporting files as missing."""
    raise error


def _source_manifest(
    source: pathlib.Path,
    *,
    expected_manifest_sha256: str | None,
) -> tuple[AcquisitionManifest, bytes]:
    """Authenticate the inventory before its paths or payload can be consumed."""

    if (source.resolve() != source) or (source.is_symlink()) or (not source.is_dir()):
        raise ValueError(f"{source=} should be a real directory without symlink parents")

    manifest_path = source / "acquisition-manifest.json"
    (manifest_bytes, metadata) = _regular_bytes(manifest_path)
    manifest_execute_bits = metadata.st_mode & 0o111

    if manifest_execute_bits:
        raise ValueError(f"Acquisition {manifest_path=}: {manifest_execute_bits=:03o} ≠ 000 (octal)")

    manifest_link_count = metadata.st_nlink

    if manifest_link_count != 1:
        raise ValueError(f"Acquisition {manifest_path=}: {manifest_link_count=} ≠ 1")

    return (read_manifest(manifest_bytes, expected_sha256=expected_manifest_sha256), manifest_bytes)


def _source_members(
    source: pathlib.Path,
    manifest: AcquisitionManifest,
) -> Iterator[tuple[str, bytes, int]]:
    """Yield admitted bytes once, then require the complete declared membership."""
    payload_files = manifest["payload_files"]

    expected_dirs = {
        parent.as_posix()
        for name in payload_files
        for parent in PurePosixPath(name).parents
        if parent != PurePosixPath(".")
    }

    actual = set()

    for (root, directories, files) in os.walk(source, followlinks=False, onerror=_raise_walk_error):
        for name in directories:
            acquisition_directory = pathlib.Path(root) / name

            if acquisition_directory.is_symlink():
                raise ValueError(f"Acquisition directory is a symlink: {acquisition_directory=}")

            acquisition_rel_directory = acquisition_directory.relative_to(source).as_posix()

            if not (acquisition_rel_directory in expected_dirs):
                raise ValueError(f"Acquisition source has an unrecorded {acquisition_rel_directory=}")

        for name in files:
            acquisition_file_path = pathlib.Path(root) / name
            acquisition_rel_path = acquisition_file_path.relative_to(source).as_posix()

            if acquisition_rel_path == "acquisition-manifest.json":
                actual.add(acquisition_rel_path)
                continue

            if not (acquisition_rel_path in payload_files):
                raise ValueError(f"Acquisition source contains an unrecorded file: {acquisition_rel_path=}")

            (content, metadata) = _regular_bytes(acquisition_file_path)

            acquisition_link_count = metadata.st_nlink

            if acquisition_link_count != 1:
                raise ValueError(f"Acquisition {acquisition_rel_path=}: {acquisition_link_count=} ≠ 1")

            _check_bytes(acquisition_rel_path, content, payload_files[acquisition_rel_path])

            # Git records executable bits, not checkout read/write permissions.
            actual_execute_bits = metadata.st_mode & 0o111

            release_execute_bits = payload_files[acquisition_rel_path]["mode"] & 0o111

            if actual_execute_bits != release_execute_bits:
                raise ValueError(f"Acquisition {acquisition_rel_path=}: {actual_execute_bits=:03o} ≠ {release_execute_bits=:03o} (octal)")

            actual.add(acquisition_rel_path)
            yield (acquisition_rel_path, content, payload_files[acquisition_rel_path]["mode"])

    unobserved_files = sorted((set(payload_files) | {"acquisition-manifest.json"}) - actual)

    if unobserved_files:
        raise ValueError(f"Acquisition source did not contain {unobserved_files=}")


def verify(
    source_dir: pathlib.Path | str,
    *,
    expected_manifest_sha256: str | None = None,
) -> AcquisitionManifest:
    """Check the complete inventory, authenticating its manifest when pinned.

    Unselected verification admits the reviewed tree during replacement.
    Runtime callers supply the independently pinned manifest digest.
    """
    source = pathlib.Path(source_dir).absolute()
    (manifest, _manifest_bytes) = _source_manifest(source, expected_manifest_sha256=expected_manifest_sha256)

    for _member in _source_members(source, manifest):
        pass

    return manifest


def _write_payload(
    destination: pathlib.Path,
    manifest_bytes: bytes,
    members: Iterable[tuple[str, bytes, int]],
) -> None:
    """Write the already-admitted inventory and member bytes without rereading source."""
    manifest_path = destination / "acquisition-manifest.json"

    with manifest_path.open("xb") as manifest_stream:
        manifest_stream.write(manifest_bytes)

    manifest_path.chmod(0o644)

    for (member_name, member_bytes, member_mode) in members:
        output_file = destination / member_name

        output_file.parent.mkdir(parents=True, exist_ok=True)

        with output_file.open("xb") as output_stream:
            output_stream.write(member_bytes)

        output_file.chmod(member_mode)

    for (directory, _children, _files) in os.walk(destination):
        pathlib.Path(directory).chmod(0o755)


def capture_source(
    *,
    source_dir: pathlib.Path,
    destination: pathlib.Path,
    expected_manifest_sha256: str,
) -> AcquisitionManifest:
    """Retain a pinned dependency under its operation's inputs.

    Authenticate the manifest, copy each admitted member once, and verify the
    retained tree. Failure leaves any partial copy with the operation owner;
    it has not been granted to an engine or published as a complete dependency.
    """
    source = pathlib.Path(source_dir).absolute()
    (manifest, manifest_bytes) = _source_manifest(source, expected_manifest_sha256=expected_manifest_sha256)
    destination = pathlib.Path(destination).absolute()

    if destination.parent.resolve(strict=True) != destination.parent:
        raise ValueError(f"Cannot capture shared tools at {destination}: its parent must be a canonical directory.")

    destination.mkdir(mode=0o755)
    _write_payload(destination, manifest_bytes, _source_members(source, manifest))
    verify(destination, expected_manifest_sha256=expected_manifest_sha256)

    return manifest


def _admit_archive(
    *,
    archive_bytes: bytes,
    expected_archive_sha256: str,
    expected_manifest_sha256: str,
) -> tuple[dict[str, bytes], AcquisitionManifest]:
    """Authenticate the exact archive before reading its manifest or payload.

    The trusted digest identifies the archive; its embedded release version
    describes those authenticated bytes and needs no separate comparison.
    """

    # The manifest is inside the download. It cannot authenticate that download.
    archive_sha256 = hashlib.sha256(archive_bytes).hexdigest()

    if archive_sha256 != expected_archive_sha256:
        raise ValueError(f"Acquisition archive checksum mismatch: {archive_sha256=} ≠ {expected_archive_sha256=}")

    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        members = archive.getmembers()
        member_counts = Counter(member.name for member in members)

        if extra_member_occurrences := member_counts - Counter(member_counts.keys()):
            raise ValueError(f"Acquisition archive contains {extra_member_occurrences=}")

        for member in members:
            archive_member_path = _relative_name(member.name)

            for parent in archive_member_path.parents:
                if parent.as_posix() in member_counts:
                    raise ValueError(f"Acquisition archive: {member.name=} has an archived {parent=}")

            if not member.isfile():
                raise ValueError(f"Acquisition archive: {member.name=} is not a file: {member.type=}")

        if member_counts["acquisition-manifest.json"] != 1:
            raise ValueError(f"{member_counts['acquisition-manifest.json']=} should be one")

        manifest_member = archive.getmember("acquisition-manifest.json")

        if manifest_member.mode != 0o644:
            raise ValueError(f"Acquisition archive manifest {manifest_member.mode=:04o} ≠ 0644 (octal)")

        payload = {member.name: archive.extractfile(member).read() for member in members}

        manifest = read_manifest(
            payload["acquisition-manifest.json"],
            expected_sha256=expected_manifest_sha256,
        )

        payload_files = manifest["payload_files"]

        expected_members = set(payload_files) | {"acquisition-manifest.json"}
        missing_members = sorted(expected_members - set(payload))

        if missing_members:
            raise ValueError(f"Acquisition archive is missing {missing_members=}")

        unrecorded_members = sorted(set(payload) - expected_members)

        if unrecorded_members:
            raise ValueError(f"Acquisition archive contains {unrecorded_members=}")

        for member in members:
            if member.name == "acquisition-manifest.json":
                continue

            entry = payload_files[member.name]
            expected_size = entry["size"]
            expected_mode = entry["mode"]

            if member.size != expected_size:
                raise ValueError(f"Acquisition archive {member.name=}: {member.size=} ≠ {expected_size=}")

            if member.mode != expected_mode:
                raise ValueError(f"Acquisition archive {member.name=}: {member.mode=:o} ≠ {expected_mode=:o} (octal)")

            _check_bytes(member.name, payload[member.name], entry)

    return (payload, manifest)


def _exchange_directories(source_directory, replacement_directory):
    """Use the existing Linux directory-exchange primitive from SECS bootstrap."""
    libc = ctypes.CDLL(None, use_errno=True)
    exchange = libc.renameat2
    exchange.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    exchange.restype = ctypes.c_int

    # AT_FDCWD is -100; RENAME_EXCHANGE (2) swaps both directory entries atomically
    if exchange(-100, os.fsencode(source_directory), -100, os.fsencode(replacement_directory), 2) != 0:
        number = ctypes.get_errno()

        raise OSError(number, os.strerror(number), os.fspath(source_directory), None, os.fspath(replacement_directory))


def _publish(source, stage):
    # Everything is verified before this single publication operation.
    # Code and its manifest change together; the consumer's pin is never rewritten.
    try:
        _exchange_directories(source, stage)
    except BaseException as error:
        error.add_note(f"Snapshot exchange did not complete normally; retain and inspect {source=} and {stage=}")
        raise

    try:
        shutil.rmtree(stage)
    except BaseException as error:
        error.add_note(f"New acquisition {source=} is published; previous snapshot cleanup failed at {stage=}")
        raise


def admit_destination(source: pathlib.Path) -> bool:
    """Admit an existing verified tree or an absent leaf in a canonical parent.

    The caller creates the intended bootstrap parent explicitly. A present,
    malformed tree is never treated as a first installation.
    """

    if not ((source.parent.resolve(strict=True) == source.parent) and source.parent.is_dir()):
        raise ValueError(f"Cannot import acquisition source: parent {source.parent} must be an existing canonical directory")

    try:
        source.lstat()
    except FileNotFoundError:
        return False

    verify(source)

    return True


def _import_admitted_destination(
    *,
    source: pathlib.Path,
    pin: ReleasePin,
    archive: pathlib.Path,
    replace_existing: bool,
) -> AcquisitionManifest:
    (archive_bytes, _metadata) = _regular_bytes(pathlib.Path(archive))

    (payload, manifest) = _admit_archive(
        archive_bytes=archive_bytes,
        expected_archive_sha256=pin["archive_sha256"],
        expected_manifest_sha256=pin["manifest_sha256"],
    )

    stage = pathlib.Path(tempfile.mkdtemp(prefix=".acquisition-next-", dir=source.parent))

    try:
        _write_payload(
            stage,
            payload["acquisition-manifest.json"],
            (
                (name, payload[name], entry["mode"])
                for (name, entry) in manifest["payload_files"].items()
            ),
        )

        verify(stage, expected_manifest_sha256=pin['manifest_sha256'])

        # A download or staging can take time. Refuse an old-source edit made
        # while this command was preparing the replacement, before exchanging.
        if replace_existing:
            verify(source)
    except BaseException as primary:
        try:
            shutil.rmtree(stage)
        except OSError as cleanup:
            raise BaseExceptionGroup("Acquisition staging failed and its cleanup also failed", [primary, cleanup])

        raise

    if replace_existing:
        _publish(source, stage)
    else:
        # Replacement uses exchange; first installation uses the existing
        # no-replacement primitive so a concurrent creator is never overwritten.
        from acquisition_tool.context import publish_directory

        try:
            publish_directory(stage, source)
        except BaseException as publication_failure:
            publication_failure.add_note(
                f"First acquisition publication did not complete normally; retain and inspect {source=} and {stage=}"
            )

            raise

    return manifest


def import_archive(
    source_dir: pathlib.Path,
    pin_file: pathlib.Path,
    archive: pathlib.Path,
) -> AcquisitionManifest:
    """Install authenticated source offline, or replace its verified old tree.

    Positional paths retain the established importer API used by issued callers.
    """
    source = pathlib.Path(source_dir).absolute()
    replace_existing = admit_destination(source)

    return _import_admitted_destination(
        source=source,
        pin=read_pin(pin_file),
        archive=archive,
        replace_existing=replace_existing,
    )


def main():
    """Expose offline source verification and authenticated archive import."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)

    for operation in ("verify", "import"):
        command = commands.add_parser(operation)

        command.add_argument("--source-dir", type=pathlib.Path, required=True)

        if operation != "verify":
            command.add_argument("--pin-file", type=pathlib.Path, required=True)

        if operation == "import":
            command.add_argument("--archive", type=pathlib.Path, required=True)

    args = parser.parse_args()

    if args.operation == "verify":
        verify(args.source_dir)
    else:
        import_archive(args.source_dir, args.pin_file, args.archive)


if __name__ == "__main__":
    main()
