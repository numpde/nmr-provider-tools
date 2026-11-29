"""Refresh SDK requirements locks from their maintained direct dependency intent."""

from tools.container_guard import require_container

require_container()

import argparse
import pathlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from sdk_build.provider_core_acquire import dependency_artifacts, acquire_artifact, verify_artifact
from tools.adapters.pip_install import hashed_requirement
from tools.wheelhouse import requirements


def projects(source):
    """Derive each environment from its maintained direct requirements."""
    package = tomllib.loads((source / "packages/provider-core/pyproject.toml").read_text())
    project = package["project"]
    runtime = project["dependencies"] + project["optional-dependencies"]["api"]
    build = package["build-system"]["requires"]

    test = [
        line.strip()
        for line in (source / "packages/provider-core/tests/requirements.in").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    roles = {}

    for (role, dependencies) in (("runtime", runtime), ("build", build), ("test", test)):
        roles["provider-core-" + role] = "\n".join(dependencies) + "\n"

    return roles


def refresh(source, output, wheelhouse=None):
    """Stage every requirements lock before the host publishes any of them."""
    with tempfile.TemporaryDirectory(prefix="sdk-lock-intent-") as temporary:
        work = pathlib.Path(temporary)
        artifacts = dependency_artifacts(source / "packages/provider-core/pyproject.toml")
        captured = work / "sources"
        captured.mkdir()
        bindings = work / "sources.in"
        for artifact in artifacts:
            cached = None if wheelhouse is None else wheelhouse / artifact["name"]
            if cached is not None and cached.is_file():
                shutil.copyfile(cached, captured / artifact["name"])
                verify_artifact(captured, artifact)
            else:
                acquire_artifact(captured, artifact)
        bindings.write_text("".join(
            artifact["distribution"] + " @ " + (captured / artifact["name"]).as_uri() + "\n" for artifact in artifacts
        ))

        for (role, content) in projects(source).items():
            project = work / (role + ".in")
            project.write_text(content)
            subprocess.run(
                [
                    "uv",
                    "--no-config",
                    "--no-cache",
                    "pip",
                    "compile",
                    str(project),
                    "--python",
                    sys.executable,
                    "--no-python-downloads",
                    "--only-binary=:all:",
                    "--default-index",
                    "https://pypi.org/simple",
                    *([] if wheelhouse is None else ["--find-links", str(wheelhouse)]),
                    *([] if role != "provider-core-runtime" or not artifacts else ["--constraint", str(bindings), *[
                        argument for artifact in artifacts for argument in ("--no-emit-package", artifact["distribution"])
                    ]]),
                    "--generate-hashes",
                    "--no-header",
                    "--no-annotate",
                    "--output-file",
                    str(output / (role + ".lock")),
                ],
                check=True,
            )
            lock = output / (role + ".lock")
            if role == "provider-core-runtime":
                # UV resolves the exact admitted wheel's dependency graph but
                # omits hashes for flat/local sources. These pins come from the
                # reviewed artifact identities whose bytes were verified above.
                with lock.open("a") as target:
                    if artifacts:
                        target.write("\n# First-party pins use the verified public artifact identities below.\n")
                    for artifact in artifacts:
                        target.write("\n" + hashed_requirement(artifact["distribution"], artifact["version"], artifact["sha256"]))
            requirements(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--source", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--wheelhouse", type=pathlib.Path)
    arguments = parser.parse_args()

    refresh(arguments.source, arguments.output, arguments.wheelhouse)


if __name__ == "__main__":
    main()
