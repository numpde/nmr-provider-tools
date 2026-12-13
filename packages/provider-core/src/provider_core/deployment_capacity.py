"""Reject contradictory source storage allowances before deployment changes.

Callers supply the selected images' upload and parser policies and the rendered
Compose service. This checks capacity declarations, not model RSS, available host
RAM, parser expansion beyond its staging allowance, or live filesystem usage.
"""

from provider_core.container_guard import require_container

require_container()

import argparse
import importlib
import json
import re
from pathlib import Path, PurePosixPath

from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.deployment_errors import SourceCapacityRejected
from provider_core.diagnostics import failure_evidence, write_stderr
from provider_core.type_requirements import require_type


def _positive_bytes(byte_count, field):
    require_type(byte_count, int, error_factory=SourceCapacityRejected.from_type_error)

    if not (byte_count > 0):
        field = Sensitive(field, Sensitivity.PUBLIC)
        byte_count = Sensitive(byte_count, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {field=} must be an explicit positive byte count; {byte_count=}")

    return byte_count


def _container_path(path_text):
    container_path = PurePosixPath(path_text)

    if not (
        (container_path.anchor == "/") and (str(container_path) == path_text) and (".." not in container_path.parts)
    ):
        path_text = Sensitive(path_text, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot identify source storage: {path_text=} must be a normalized absolute container path")

    return container_path


def _tmpfs_bytes(size):
    if type(size) is int:
        return _positive_bytes(size, "tmpfs size")

    # Linux tmpfs accepts byte counts with binary K/M/G suffixes.
    # Percentage limits depend on the host and cannot establish this allowance.
    matched = re.fullmatch(r"([0-9]+)([kKmMgG]?)", size)

    if not (matched is not None):
        size = Sensitive(size, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {size=} must be a fixed tmpfs byte count, optionally followed by K, M or G")

    (number, suffix) = matched.groups()
    units = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}

    return _positive_bytes(int(number) * units[suffix.lower()], "tmpfs size")


def _memory_bytes(memory_limit):
    # Compose's JSON byte-value fields may be decimal strings even after unit
    # normalization. They are counts, not new consumer policy defaults.
    if (type(memory_limit) is str) and re.fullmatch(r"[0-9]+", memory_limit):
        memory_limit = int(memory_limit)

    return _positive_bytes(memory_limit, "container mem_limit")


def _scratch_bytes(service, scratch):
    inherited_mounts = service.get("volumes_from")

    if not (not inherited_mounts):
        inherited_mounts = Sensitive(inherited_mounts, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot identify source storage with {inherited_mounts=}: inherited mounts are absent from the rendered service")

    mounts = []

    # silent-defaults: allow-contract -- An omitted Compose tmpfs list declares no such mounts.
    for declaration in service.get("tmpfs", ()):
        (target, _, options) = declaration.partition(":")
        sizes = [option.removeprefix("size=") for option in options.split(",") if option.startswith("size=")]

        mounts.append((_container_path(target), "tmpfs", sizes, "ro" in options.split(",")))

    # silent-defaults: allow-contract -- An omitted Compose volumes list declares no such mounts.
    for volume in service.get("volumes", ()):
        # silent-defaults: allow-contract -- Absent tmpfs options yield a missing size, which the selected-mount guard refuses.
        sizes = [volume.get("tmpfs", {}).get("size")]

        mounts.append((_container_path(volume["target"]), volume["type"], sizes, volume.get("read_only")))

    # Compose configs and secrets also mount files; explicit targets can hide
    # source scratch even though they do not appear in the volumes collection.
    for (kind, default_directory) in (("configs", "/"), ("secrets", "/run/secrets/")):
        # silent-defaults: allow-contract -- Omitted Compose configs or secrets declare no file mounts.
        for grant in service.get(kind, ()):
            # silent-defaults: allow-contract -- Compose mounts unnamed targets at /<config-name> or /run/secrets/<secret-name> on Linux.
            target = grant.get("target", default_directory + grant["source"])

            mounts.append((_container_path(target), kind, [], True))

    for (target, _, _, _) in mounts:
        if not ((target == scratch) or not target.is_relative_to(scratch)):
            mount_target = Sensitive(str(target), Sensitivity.OPERATOR)
            scratch_path = Sensitive(str(scratch), Sensitivity.OPERATOR)

            raise SourceCapacityRejected(t"Cannot identify source storage: {mount_target=} splits the scratch tree {scratch_path=}")

    enclosing = [mount for mount in mounts if scratch.is_relative_to(mount[0])]

    if not (enclosing):
        scratch_path = Sensitive(str(scratch), Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {scratch_path=} has no declared tmpfs mount")

    depth = max(len(mount[0].parts) for mount in enclosing)
    nearest = [mount for mount in enclosing if len(mount[0].parts) == depth]

    if not (len(nearest) == 1):
        scratch_path = Sensitive(str(scratch), Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot identify source storage: multiple mounts cover {scratch_path=} at the same target")

    (target, kind, sizes, read_only) = nearest[0]

    if not (kind == "tmpfs"):
        scratch_path = Sensitive(str(scratch), Sensitivity.OPERATOR)
        mount_kind = Sensitive(kind, Sensitivity.OPERATOR)
        mount_target = Sensitive(str(target), Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {scratch_path=} is covered by {mount_kind=} at {mount_target=}, rather than private tmpfs")

    if not (not read_only):
        mount_target = Sensitive(str(target), Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: tmpfs at {mount_target=} is read-only")

    if not ((len(sizes) == 1) and (sizes[0] is not None)):
        mount_target = Sensitive(str(target), Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: tmpfs at {mount_target=} needs exactly one explicit size")

    return _tmpfs_bytes(sizes[0])


def require_source_capacity(service, *, scratch_path, retained_bytes, staging_bytes, working_bytes):
    """Check one serialized reader's storage policy against normalized Compose.

    The caller owns selection of the reader, its scratch path and all three
    allowances. Supply counts from the actual upload/parser configuration, and
    an explicit allowance for other files in the same mount. These allowances
    must fit both scratch and a finite memory limit. They do not bound other
    writes or reserve memory; model and process sizing stays with the application.
    No engine or filesystem operation is performed.
    """
    retained_bytes = _positive_bytes(retained_bytes, "retained source bytes")
    staging_bytes = _positive_bytes(staging_bytes, "parser staging bytes")
    working_bytes = _positive_bytes(working_bytes, "other working bytes")
    scratch_bytes = _scratch_bytes(service, _container_path(scratch_path))
    memory_bytes = _memory_bytes(service.get("mem_limit"))
    required_bytes = retained_bytes + staging_bytes + working_bytes

    if not (required_bytes <= scratch_bytes):
        retained_bytes = Sensitive(retained_bytes, Sensitivity.OPERATOR)
        staging_bytes = Sensitive(staging_bytes, Sensitivity.OPERATOR)
        working_bytes = Sensitive(working_bytes, Sensitivity.OPERATOR)
        scratch_bytes = Sensitive(scratch_bytes, Sensitivity.OPERATOR)
        required_bytes = Sensitive(required_bytes, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {retained_bytes=} + {staging_bytes=} + {working_bytes=} requires {required_bytes=}, exceeding {scratch_bytes=}")

    if not (required_bytes <= memory_bytes):
        required_bytes = Sensitive(required_bytes, Sensitivity.OPERATOR)
        memory_bytes = Sensitive(memory_bytes, Sensitivity.OPERATOR)

        raise SourceCapacityRejected(t"Cannot deploy source reader: {required_bytes=} exceeds {memory_bytes=}; tmpfs usage is charged to container memory")


def main() -> None:
    """Check captured allowances using the selected image's native reader hook."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("reader_module", help="Installed module exposing source_staging_bytes")
    parser.add_argument("request", type=Path)
    arguments = parser.parse_args()
    reader = importlib.import_module(arguments.reader_module)
    request = json.loads(arguments.request.read_bytes())

    try:
        require_source_capacity(
            request["service"],
            scratch_path=request["scratch_path"],
            retained_bytes=request["retained_bytes"],
            staging_bytes=reader.source_staging_bytes(),
            working_bytes=request["working_bytes"],
        )
    except SourceCapacityRejected as error:
        write_stderr(
            json
            .dumps(
                {
                    "operation": "check source deployment capacity",
                    "failure": failure_evidence(error, secrets=()),
                }
            )
            .encode()
        )

        raise SystemExit(2) from None

    print("true")


if __name__ == "__main__":
    main()
