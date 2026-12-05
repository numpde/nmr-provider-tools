"""Project SDK dependency intent for the common package resolver.

Package metadata owns runtime and backend requirements. This command only writes
reviewable environment projects; Wheelhouse resolves each complete environment
and the shared package lane captures, applies and acquires its lock.
"""

import argparse
import hashlib
import json
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit


def environment_project(
    *,
    project_name: str,
    requires_python: str,
    dependencies: list[str],
    groups: dict[str, list[str]],
    sources: dict[str, dict[str, str]],
) -> str:
    """Render the fixed project shape consumed by the shared package owner."""

    project_lines = [
        "# Generated from SDK package/release intent by sdk_build.refresh_locks.",
        "# Change that intent, then run make packages/intent; do not edit this view.",
        "[project]",
        f"name = {json.dumps(project_name)}",
        'version = "0"',
        f"requires-python = {json.dumps(requires_python)}",
        f"dependencies = {json.dumps(dependencies)}",
    ]

    if groups:
        project_lines.extend(("", "[dependency-groups]"))

        project_lines.extend(
            f"{json.dumps(group_name)} = {json.dumps(requirements)}"
            for (group_name, requirements) in groups.items()
        )

    project_lines.extend(("", "[tool.wheelhouse]", 'index = "https://pypi.org/simple"'))

    for (distribution, artifact_binding) in sources.items():
        project_lines.extend(("", f"[tool.wheelhouse.sources.{json.dumps(distribution)}]"))

        project_lines.extend(
            f"{field_name} = {json.dumps(field_value)}"
            for (field_name, field_value) in artifact_binding.items()
        )

    return "\n".join(project_lines) + "\n"


def dependency_sources(metadata: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Bind first-party release identities to exact authored direct dependencies.

    Wheelhouse owns transfer and graph admission. This SDK projection ensures
    its issued artifact table cannot silently override package metadata.
    """
    sources: dict[str, dict[str, str]] = {}

    for artifact in metadata["tool"]["provider-core"]["dependency-artifacts"]:
        if (
            (set(artifact) != {"distribution", "version", "url", "sha256"}) or
            not all(
                isinstance(value, str)
                for value in artifact.values()
            )
        ):
            raise ValueError("SDK dependency artifacts require distribution, version, public URL and SHA256")

        distribution = artifact["distribution"]
        version = artifact["version"]

        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", distribution) or (distribution in sources):
            raise ValueError(f"Cannot bind SDK artifact {distribution!r}: use one unique canonical distribution name")

        if f"{distribution}=={version}" not in metadata["project"]["dependencies"]:
            raise ValueError(f"Cannot bind SDK artifact {distribution!r}: its version must match an exact direct dependency")

        origin = urlsplit(artifact["url"])
        filename = f"{distribution.replace('-', '_')}-{version}-py3-none-any.whl"

        if (
            (origin.scheme != "https") or
            (not origin.hostname) or
            (origin.username is not None) or
            (origin.password is not None) or
            origin.query or
            origin.fragment or
            (PurePosixPath(origin.path).name != filename) or
            any(
                character.isspace()
                for character in artifact["url"]
            )
        ):
            raise ValueError(f"Cannot bind SDK artifact {distribution!r}: select its exact public HTTPS universal wheel")

        if not re.fullmatch(r"[0-9a-f]{64}", artifact["sha256"]):
            raise ValueError(f"Cannot bind SDK artifact {distribution!r}: declare its SHA256 digest")

        sources[distribution] = {"wheel": artifact["url"], "sha256": artifact["sha256"]}

    return sources


def project_views(repository: Path) -> dict[str, str]:
    """Derive complete role inputs without maintaining a second dependency list."""
    core_metadata = tomllib.loads((repository / "packages/provider-core/pyproject.toml").read_text())
    diagnostics_metadata = tomllib.loads((repository / "packages/nmr-diagnostics/pyproject.toml").read_text())
    core_project = core_metadata["project"]

    test_requirements = [
        requirement.strip()
        for requirement in (repository / "packages/provider-core/tests/requirements.in").read_text().splitlines()
        if requirement.strip() and not requirement.lstrip().startswith("#")
    ]

    core_sources = dependency_sources(core_metadata)
    installer = json.loads((repository / "requirements/installer-release.json").read_text())
    installer_version = installer["name"].removeprefix("pip-").removesuffix("-py3-none-any.whl")
    installer_requirement = f"pip=={installer_version}"
    installer_source = {"pip": {"wheel": installer["url"], "sha256": installer["sha256"]}}
    api_requirements = core_project["optional-dependencies"]["api"]
    delivery_release = json.loads((repository / "requirements/delivery-release.json").read_text())
    delivery_version = delivery_release["version"]
    delivery_wheel = f"provider_core-{delivery_version}-py3-none-any.whl"

    delivery_sources = {
        "provider-core": {
            "wheel": f"https://github.com/numpde/nmr-provider-tools/releases/download/v{delivery_version}/{delivery_wheel}",
            "sha256": delivery_release["wheel_sha256"],
        },
    }

    delivery_sources.update(delivery_release["sources"])

    return {
        "provider-core.pyproject.toml": environment_project(
            project_name="provider-core-maintainer",
            requires_python=core_project["requires-python"],
            dependencies=core_project["dependencies"],
            groups={
                "api": api_requirements,
                "qualification": [*api_requirements, *test_requirements, *core_metadata["build-system"]["requires"]],
            },
            sources=core_sources,
        ),
        "backend.pyproject.toml": environment_project(
            project_name="provider-core-build-backends",
            requires_python=core_project["requires-python"],
            dependencies=[installer_requirement],
            groups={
                "provider-core": core_metadata["build-system"]["requires"],
                "nmr-diagnostics": diagnostics_metadata["build-system"]["requires"],
            },
            sources=installer_source,
        ),
        "checker.pyproject.toml": environment_project(
            project_name="provider-core-checker",
            requires_python=core_project["requires-python"],
            dependencies=[installer_requirement],
            groups={},
            sources=installer_source,
        ),
        "delivery.pyproject.toml": environment_project(
            project_name="provider-core-delivery",
            requires_python=core_project["requires-python"],
            dependencies=[f"provider-core[api]=={delivery_version}"],
            groups={},
            sources=delivery_sources,
        ),
    }


def publish_views(*, repository: Path, destination: Path, check: bool) -> None:
    """Publish deterministic source views, or reject stale views before use."""

    for (filename, contents) in project_views(repository).items():
        project_path = destination / filename

        if check:
            if project_path.read_text() != contents:
                raise ValueError(f"Cannot use {project_path}: SDK dependency intent changed; run make packages/intent.")
        else:
            project_path.write_text(contents)


def capture_environment_evidence(*, repository: Path, selections: Path, output: Path) -> None:
    """Bind prepared role artifacts to the captured SDK dependency inputs."""
    environments = {}

    for role_directory in sorted(selections.iterdir()):
        if not role_directory.is_dir():
            continue  # Shared snapshots also retain sibling provenance records.

        environment = json.loads((role_directory / "package.json").read_bytes())

        for (relative_path, expected_digest) in environment["input_hashes"].items():
            captured_digest = hashlib.sha256((repository / relative_path).read_bytes()).hexdigest()

            if captured_digest != expected_digest:
                raise ValueError(f"Cannot qualify {role_directory.name}: prepared environment differs from {relative_path}; rebuild that role.")

        selected_lock = (role_directory / "wheelhouse.lock").read_bytes()

        if selected_lock != (repository / environment["lock"]).read_bytes():
            raise ValueError(f"Cannot qualify {role_directory.name}: its complete lock changed; rebuild that role.")

        environments[role_directory.name] = json.loads((role_directory / "checked.json").read_bytes())
        environments[role_directory.name]["lock_sha256"] = hashlib.sha256(selected_lock).hexdigest()

    output.write_text(json.dumps(environments, sort_keys=True, indent=2) + "\n")


def main() -> None:
    """Project dependency intent or bind a recipe's captured environment records."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--selections", type=Path)
    arguments = parser.parse_args()

    if arguments.selections is None:
        publish_views(repository=arguments.source, destination=arguments.output, check=arguments.check)
    else:
        capture_environment_evidence(
            repository=arguments.source,
            selections=arguments.selections,
            output=arguments.output
        )


if __name__ == "__main__":
    main()
