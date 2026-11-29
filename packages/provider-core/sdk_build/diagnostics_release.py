"""Build and qualify the dependency-free diagnostics release in the SDK lane.

The publisher still owns destination, clean source, draft verification and
publication. This profile owns only the common distribution's closed artifacts
and installed producer tests; API/native/acquisition dependencies do not apply.
"""

from tools.container_guard import require_container

require_container()

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
import zipfile

from sdk_build.core_environment import (
    build_source_wheel, create_environment, digest, install_environment,
    normalize_sdist, package_listing, source_file_identity, source_inventory,
)
from operations.release.qualify import unpack_source
from tools.adapters.pip_install import pip_command


def project_version(source):
    project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
    if project["name"] != "nmr-diagnostics" or project["dependencies"] != []:
        raise ValueError("The diagnostics release must remain dependency-free")
    version = project["version"]
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError("The diagnostics release requires a stable version")
    return version


def build(source, output, pool, build_lock, revision):
    version = project_version(source)
    prefix = "nmr_diagnostics-" + version
    with tempfile.TemporaryDirectory(prefix="diagnostics-build-") as temporary:
        scratch = Path(temporary)
        builder = scratch / "builder"
        python = install_environment(builder, build_lock, pool)
        staged = build_source_wheel(source=source, staged_source=scratch / "source", python=python, output=output)
        subprocess.run(
            [str(python), "-I", "-B", str(Path(__file__).with_name("build_sdist.py")), str(output)],
            cwd=staged, check=True, env=os.environ | {"SOURCE_DATE_EPOCH": "315532800"},
        )
    sdist = output / (prefix + ".tar.gz")
    normalize_sdist(sdist)
    wheel = output / (prefix + "-py3-none-any.whl")
    metadata, listing = package_listing(wheel, version, distribution="nmr_diagnostics", tag="nmr-diagnostics-v" + version)
    (output / (wheel.name + ".metadata")).write_bytes(metadata)
    (output / (prefix + "-simple.html")).write_bytes(listing)
    files = sorted(output.iterdir())
    record = output / (prefix + "-release.json")
    record.write_text(json.dumps({
        "source_revision": revision,
        "build_lock_sha256": digest(build_lock),
        "source_files": source_inventory(source),
        "files": {path.name: digest(path) for path in files},
    }, sort_keys=True, indent=2) + "\n")
    (output / (prefix + "-sha256.json")).write_text(json.dumps({
        path.name: digest(path) for path in [*files, record]
    }, sort_keys=True, indent=2) + "\n")


def installed_tests(wheel, source, scratch):
    python = create_environment(scratch / "installed")
    lock = scratch / "install.lock"
    # The artifact directory also contains the public discovery HTML. Select
    # the admitted local wheel itself; pip must not follow that page's links.
    lock.write_text("nmr-diagnostics @ " + wheel.as_uri() + " --hash=sha256:" + digest(wheel) + "\n")
    subprocess.run([*pip_command(python),
        "install", "--no-index", "--no-deps", "--require-hashes", "-r", str(lock),
    ], check=True)
    subprocess.run([*pip_command(python), "check"], check=True)
    # Tests are committed inputs, while the producer imports only the installed
    # wheel. Isolated Python ignores source overlays and the caller's PYTHONPATH.
    subprocess.run([str(python), "-I", "-B", "-c", "\n".join((
        "import pathlib, sys, unittest, nmr_diagnostics",
        "assert pathlib.Path(nmr_diagnostics.__file__).is_relative_to(sys.prefix)",
        "sys.path.insert(0, sys.argv[1])",
        "suite = unittest.defaultTestLoader.loadTestsFromNames(['test_core', 'test_codec'])",
        "result = unittest.TextTestRunner(verbosity=2).run(suite)",
        "raise SystemExit(not result.wasSuccessful())",
    )), str(source / "tests")], check=True)


def qualify(source, output, pool, build_lock, revision):
    version = project_version(source)
    prefix = "nmr_diagnostics-" + version
    wheel = output / (prefix + "-py3-none-any.whl")
    record = json.loads((output / (prefix + "-release.json")).read_text())
    if record["source_revision"] != revision or record["source_files"] != source_inventory(source) or record["build_lock_sha256"] != digest(build_lock):
        raise ValueError("Diagnostics artifacts do not identify the captured source")
    expected_names = {wheel.name, wheel.name + ".metadata", prefix + ".tar.gz", prefix + "-simple.html"}
    if set(record["files"]) != expected_names:
        raise ValueError("Diagnostics artifact inventory differs from the release profile")
    for name, checksum in record["files"].items():
        if digest(output / name) != checksum:
            raise ValueError("Diagnostics artifact hash differs from its release record")
    manifest = json.loads((output / (prefix + "-sha256.json")).read_text())
    if manifest != {name: digest(output / name) for name in [*expected_names, prefix + "-release.json"]}:
        raise ValueError("Diagnostics checksum manifest differs from the exact artifacts")
    if {path.name for path in output.iterdir()} != {*manifest, prefix + "-sha256.json"}:
        raise ValueError("Diagnostics release contains unexpected or missing artifacts")
    metadata, listing = package_listing(wheel, version, distribution="nmr_diagnostics", tag="nmr-diagnostics-v" + version)
    if (output / (wheel.name + ".metadata")).read_bytes() != metadata or (output / (prefix + "-simple.html")).read_bytes() != listing:
        raise ValueError("Diagnostics discovery metadata differs from the issued wheel")
    payload = {name.removeprefix("src/"): (source / name).read_bytes() for name in record["source_files"] if name.startswith("src/")}
    with zipfile.ZipFile(wheel) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError("Diagnostics wheel contains duplicate members")
        if {name for name in archive.namelist() if name.startswith("nmr_diagnostics/")} != set(payload):
            raise ValueError("Diagnostics wheel runtime inventory differs from captured source")
        for name, content in payload.items():
            if archive.read(name) != content:
                raise ValueError("Diagnostics wheel runtime bytes differ from captured source")
    with tempfile.TemporaryDirectory(prefix="diagnostics-qualify-", dir="/runtime") as temporary:
        scratch = Path(temporary)
        extracted = unpack_source(output / (prefix + ".tar.gz"), scratch / "sdist", version, distribution="nmr_diagnostics")
        generated = {"PKG-INFO", "setup.cfg"} | {
            "src/nmr_diagnostics.egg-info/" + name
            for name in ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "top_level.txt")
        }
        if set(source_inventory(extracted)) != set(record["source_files"]) | generated:
            raise ValueError("Diagnostics source archive contains unexpected or missing files")
        for name, identity in record["source_files"].items():
            if source_file_identity(extracted / name) != identity:
                raise ValueError("Diagnostics source distribution lost a captured source file")
        rebuilt = scratch / "rebuilt"
        rebuilt.mkdir()
        builder = scratch / "builder"
        python = install_environment(builder, build_lock, pool)
        build_source_wheel(source=extracted, staged_source=scratch / "rebuild-source", python=python, output=rebuilt)
        if (rebuilt / wheel.name).read_bytes() != wheel.read_bytes():
            raise ValueError("Diagnostics source distribution does not reproduce the issued wheel")
        for candidate, directory in ((wheel, scratch / "original"), (rebuilt / wheel.name, scratch / "rebuild")):
            directory.mkdir()
            installed_tests(candidate, source, directory)
    for path in sorted(output.iterdir()):
        print("QUALIFIED_SHA256", digest(path), path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "qualify"))
    for name in ("source", "output", "pool", "build-lock"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--revision", required=True)
    arguments = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", arguments.revision):
        parser.error("revision must identify committed source")
    action = build if arguments.action == "build" else qualify
    action(arguments.source, arguments.output, arguments.pool, arguments.build_lock, arguments.revision)


if __name__ == "__main__":
    main()
