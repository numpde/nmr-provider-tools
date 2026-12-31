"""Build one released host payload and derive its cold-start source closure."""

from tools.container_guard import require_container

require_container()

import ast
import gzip
import hashlib
import io
import json
import os
import re
import reprlib
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from tools.artifacts import fsync_directory, regular_file
from tools.installer import release as installer_release
from tools.installer import wheel_bytes


# One immutable inventory owns host-source membership and cold-start scope.
# True means the file is required before an installed runtime is available.
# repo-check: allow-module-constant
SOURCE_FILES = MappingProxyType(
    {
        "acquisition_tool/owner.sh": False,
        "acquisition_tool/gateway.py": False,
        "acquisition_tool/compose.sh": False,
        "acquisition_tool/source_update.py": True,
        "acquisition_tool/source_download.py": True,
        "acquisition_tool/maintain_source.sh": True,
        "acquisition_tool/adapters/__init__.py": True,
        "acquisition_tool/adapters/public_release.py": True,
        "acquisition_tool/__init__.py": True,
        "acquisition_tool/identity_main.py": False,
        "acquisition_tool/dns.py": True,
        "acquisition_tool/context.py": True,
        "tools/inference_native.sh": True,
        "tools/docker_client.sh": False,
        "tools/docker_context.sh": False,
        "tools/container_operation.sh": False,
        "tools/image_build.sh": False,
        "hub/__init__.py": True,
        "hub/image_build.py": False,
        "hub/complete_environment.py": False,
        "hub/debian.py": False,
        "hub/artifacts.py": False,
        "hub/image_identity.py": False,
        "tools/image_retirement.sh": False,
        "hub/image_retirement.py": False,
        "tools/run_recovery.sh": False,
        "hub/run_recovery.py": False,
        "tools/test.sh": False,
        "hub/test_suite.py": False,
        "tools/package.sh": False,
        "tools/hub.mk": True,
        "images/python.Dockerfile": False,
        "tools/image_lifecycle.sh": False,
        "hub/work.py": True,
        "hub/operation_report.py": False,
        "tools/operator.sh": True,
        "tools/acquire.sh": False,
        "tools/weights.sh": False,
        "hub/weights.py": False,
        "tools/deployment.sh": False,
        "hub/deployment.py": False,
        "hub/deployment_status.py": False,
        "hub/deployment_intent.py": False,
    }
)

# The proxy and its logging formatter use the SDK's canonical sources.
# repo-check: allow-module-constant
PROXY_FILES = (
    "__init__.py",
    "container_guard.py",
    "bound_http_proxy.py",
    "diagnostic_text.py",
    "adapters/__init__.py",
    "adapters/dns.py",
    "adapters/http_proxy.py",
    "validation/__init__.py",
    "validation/upstream/__init__.py",
    "validation/upstream/dns.py",
    "validation/upstream/host_resolver.py",
    "validation/upstream/http_proxy.py",
)

# Consumers bake this qualified helper package and its inputs into tool images.
# repo-check: allow-module-constant
INSTALLER_SOURCES = (
    ("packages/type-requirements/src/type_requirements.py", "type_requirements.py"),
    ("tools/installer.py", "acquisition_tool/installer/tools/installer.py"),
    ("tools/container_guard.py", "acquisition_tool/installer/tools/container_guard.py"),
    ("tools/adapters/__init__.py", "acquisition_tool/installer/tools/adapters/__init__.py"),
    ("tools/adapters/pip_install.py", "acquisition_tool/installer/tools/adapters/pip_install.py"),
    ("requirements/installer-release.json", "acquisition_tool/installer/requirements/installer-release.json"),
)


def _add(archive_members: dict[str, bytes], member_name: str, member_bytes: bytes) -> None:
    member_path = PurePosixPath(member_name)

    if not (
        (not member_path.is_absolute()) and (".." not in member_path.parts) and (member_path.as_posix() == member_name)
    ):
        raise ValueError(f"{member_name=} should be a canonical relative path within the acquisition archive")

    if not (member_name not in archive_members):
        raise ValueError(f"{member_name=} should appear only once in the acquisition archive")

    archive_members[member_name] = member_bytes


def dependency_files(*, wheel_pool: Path, wheel_hashes: dict[str, str]) -> tuple[dict[str, bytes], dict[str, str]]:
    """Capture the locked bootstrap wheels and retain their exact byte identities."""
    (archive_members, dependency_hashes) = ({}, {})

    for (wheel_name, expected_sha256) in wheel_hashes.items():
        # Hash the captured bytes so pool replacement cannot rebind the payload.
        with regular_file(wheel_pool / wheel_name) as wheel_stream:
            captured_wheel_bytes = wheel_stream.read()

        wheel_sha256 = hashlib.sha256(captured_wheel_bytes).hexdigest()

        if not (wheel_sha256 == expected_sha256):
            raise ValueError(
                f"Cannot bundle {wheel_name=!s}: captured SHA-256 {wheel_sha256=!s} "
                f"differs from locked acquisition SHA-256 {expected_sha256=!s}"
            )

        with zipfile.ZipFile(io.BytesIO(captured_wheel_bytes)) as wheel_archive:
            for wheel_member in wheel_archive.infolist():
                if not wheel_member.is_dir():
                    _add(archive_members, wheel_member.filename, wheel_archive.read(wheel_member))

        dependency_hashes[wheel_name] = wheel_sha256

    return (archive_members, dependency_hashes)


def contents(
    *,
    wheel_pool: Path,
    repository_root: Path,
    core_wheel: Path,
    bootstrap_selection: Path,
    source_revision: str,
    host_version: str | None = None,
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Assemble the source payload and its published inventory without writing it."""
    expected_revision_pattern = r"[0-9a-f]{40}"

    if not re.fullmatch(expected_revision_pattern, source_revision):
        raise ValueError(f"{reprlib.repr(source_revision)=} should match {expected_revision_pattern=}")

    release_version = core_wheel.name.removeprefix("provider_core-").removesuffix("-py3-none-any.whl")

    expected_version_pattern = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"

    if not re.fullmatch(expected_version_pattern, release_version):
        raise ValueError(f"{reprlib.repr(release_version)=} should match {expected_version_pattern=} for {reprlib.repr(core_wheel.name)=}")

    if host_version is not None:
        if not re.fullmatch(expected_version_pattern, host_version):
            raise ValueError(f"{host_version=} should be a stable host release version")

        release_version = host_version

    with regular_file(bootstrap_selection) as selection_stream:
        checked_selection = json.load(selection_stream)

    wheel_hashes = {
        wheel_entry["filename"]: wheel_entry["sha256"]
        for wheel_entry in checked_selection["artifact_entries"]
    }

    proxy_members: dict[str, bytes] = {}

    with zipfile.ZipFile(core_wheel) as core_archive:
        core_members = core_archive.namelist()
        proxy_sources = list(PROXY_FILES)

        # Older pinned SDKs lack the helpers; newer ones must supply the complete pair
        type_helpers = ("type_requirements.py", "_type_requirements.py")

        proxy_member = "provider_core/bound_http_proxy.py"
        proxy_needs_helpers = False

        if proxy_member in core_members:
            proxy_needs_helpers = any(
                (
                    (
                        isinstance(import_node, ast.ImportFrom) and
                        (
                            (import_node.level, import_node.module)
                            in {(0, "provider_core.type_requirements"), (1, "type_requirements")}
                        )
                    )
                    for import_node in ast.walk(ast.parse(core_archive.read(proxy_member), filename=proxy_member))
                ),
            )

        if (
            (proxy_needs_helpers) or
            any(
                (("provider_core/" + module_path) in core_members)
                for module_path in type_helpers
            )
        ):
            proxy_sources.extend(type_helpers)

        # Packaged defaults and their reader are one dependency of the cold
        # proxy. Existing wheels without either keep their existing bootstrap.
        policy_members = ("policy_defaults.py", "defaults.toml")

        proxy_needs_defaults = any(
            (isinstance(import_node, ast.ImportFrom) and (import_node.module == "provider_core.policy_defaults"))
            for module_path in PROXY_FILES
            if (("provider_core/" + module_path) in core_members) and module_path.endswith(".py")
            for import_node in ast.walk(ast.parse(core_archive.read("provider_core/" + module_path)))
        )

        if proxy_needs_defaults or any((("provider_core/" + member) in core_members) for member in policy_members):
            proxy_sources.extend(policy_members)

        if any(
            (isinstance(import_node, ast.ImportFrom) and (import_node.module == "provider_core.time_limits"))
            for module_path in PROXY_FILES
            if (("provider_core/" + module_path) in core_members) and module_path.endswith(".py")
            for import_node in ast.walk(ast.parse(core_archive.read("provider_core/" + module_path)))
        ):
            proxy_sources.append("time_limits.py")

        for module_path in proxy_sources:
            member_name = "provider_core/" + module_path

            member_count = core_members.count(member_name)

            if not (member_count == 1):
                raise ValueError(f"{member_count=} should be one for {member_name=} in {reprlib.repr(core_wheel)=}")

            proxy_members[member_name] = core_archive.read(member_name)

    return assemble_contents(
        wheel_pool=wheel_pool,
        repository_root=repository_root,
        wheel_hashes=wheel_hashes,
        proxy_members=proxy_members,
        release_version=release_version,
        source_revision=source_revision,
    )


def assemble_contents(
    *,
    wheel_pool: Path,
    repository_root: Path,
    wheel_hashes: dict[str, str],
    proxy_members: dict[str, bytes],
    release_version: str,
    source_revision: str,
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Share authored payload and manifest assembly between release and stage zero."""
    (archive_members, dependency_hashes) = dependency_files(wheel_pool=wheel_pool, wheel_hashes=wheel_hashes)

    for member_name in SOURCE_FILES:
        authored_file = repository_root / "host" / member_name

        if member_name.startswith("acquisition_tool/"):
            authored_file = repository_root / "packages/acquisition" / member_name

        _add(archive_members, member_name, authored_file.read_bytes())

    _add(
        archive_members,
        "compose/acquisition.yml",
        (repository_root / "packages/acquisition/compose/acquisition.yml").read_bytes(),
    )

    for (installer_source, issued_name) in INSTALLER_SOURCES:
        _add(archive_members, issued_name, (repository_root / installer_source).read_bytes())

    installer_pin = installer_release(repository_root / "requirements/installer-release.json")

    _add(
        archive_members,
        "acquisition_tool/installer/wheels/" + installer_pin["name"],
        wheel_bytes(wheel_pool / installer_pin["name"], installer_pin),
    )

    dependency_hashes[installer_pin["name"]] = installer_pin["sha256"]

    for (member_name, member_bytes) in proxy_members.items():
        _add(archive_members, member_name, member_bytes)

    # Bootstrap membership is a projection of this inventory, not another roster.
    bootstrap_files = sorted(
        [
            member_name
            for (member_name, is_cold) in SOURCE_FILES.items()
            if is_cold
        ]
        + [
            member_name
            for member_name in proxy_members
            if member_name.startswith('provider_core/')
        ]
        + ['type_requirements.py']
    )

    _add(archive_members, 'bootstrap-files.json', (json.dumps(bootstrap_files, indent=2) + '\n').encode())

    payload_inventory = {
        member_name: {
            "sha256": hashlib.sha256(member_bytes).hexdigest(),
            "size": len(member_bytes),
            "mode": 0o644,
        }
        for (member_name, member_bytes) in sorted(archive_members.items())
    }

    # Verify both captured scripts even if the source pin omits an entry.
    with regular_file(repository_root / "requirements/container-tools.json") as source_pin:
        container_tools = json.load(source_pin)

    container_tools_revision = container_tools.get("revision") if isinstance(container_tools, dict) else None

    if not (isinstance(container_tools_revision, str) and re.fullmatch("[0-9a-f]{40}", container_tools_revision)):
        raise ValueError(f"Cannot verify container-tools: {container_tools_revision=} must identify a full Git commit in requirements/container-tools.json")

    for container_tool in ("tools/inference_native.sh", "tools/docker_client.sh"):
        expected_sha256 = container_tools.get(container_tool)
        captured_sha256 = payload_inventory[container_tool]["sha256"]

        if not (captured_sha256 == expected_sha256):
            raise ValueError(f"{captured_sha256=} should match container-tools {container_tools_revision} {expected_sha256=} for host/{container_tool}")

    manifest_bytes = (
        json.dumps(
            {
                "release_version": release_version,
                "source_revision": source_revision,
                "payload_files": payload_inventory,
                "dependency_inputs": dependency_hashes,
            },
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode()

    _add(archive_members, "acquisition-manifest.json", manifest_bytes)

    # The public issuer identifies every archive member, including the manifest.
    # Only the embedded inventory excludes itself; the archive digest covers it.
    source_inventory = dict(payload_inventory)

    source_inventory["acquisition-manifest.json"] = {
        "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "size": len(manifest_bytes),
        "mode": 0o644,
    }

    return (archive_members, {"source_files": source_inventory, "dependency_inputs": dependency_hashes})


def build(
    *,
    wheel_pool: Path,
    archive_path: Path,
    repository_root: Path,
    core_wheel: Path,
    bootstrap_selection: Path,
    source_revision: str,
    host_version: str | None = None,
) -> dict[str, Any]:
    """Publish the deterministic archive only after tar/gzip closure and file fsync."""

    (archive_members, source_record) = contents(
        wheel_pool=wheel_pool,
        repository_root=repository_root,
        core_wheel=core_wheel,
        bootstrap_selection=bootstrap_selection,
        source_revision=source_revision,
        host_version=host_version,
    )

    return write_archive(archive_path, archive_members, source_record)


def write_archive(
    archive_path: Path,
    archive_members: dict[str, bytes],
    source_record: dict[str, Any],
) -> dict[str, Any]:
    """Retain the existing deterministic archive publication for both callers."""

    with tempfile.NamedTemporaryFile(
        prefix="." + archive_path.name + ".",
        suffix=".part",
        dir=archive_path.parent,
    ) as temporary_archive:
        with (
            gzip.GzipFile(fileobj=temporary_archive, mode="wb", filename="", mtime=315532800) as gzip_stream,
            tarfile.open(fileobj=gzip_stream, mode="w", format=tarfile.USTAR_FORMAT) as tar_archive,
        ):
            for (member_name, member_bytes) in sorted(archive_members.items()):
                tar_member = tarfile.TarInfo(member_name)
                tar_member.size = len(member_bytes)
                tar_member.mode = 0o644
                tar_member.mtime = 315532800
                tar_member.uid = tar_member.gid = 0
                tar_member.uname = tar_member.gname = ""

                tar_archive.addfile(tar_member, io.BytesIO(member_bytes))

        temporary_archive.flush()
        os.fchmod(temporary_archive.fileno(), 0o644)
        os.fsync(temporary_archive.fileno())
        os.link(temporary_archive.name, archive_path)
        fsync_directory(archive_path.parent)

    return source_record
