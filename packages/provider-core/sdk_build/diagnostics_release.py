"""Build and qualify diagnostics artifacts in explicitly prepared roles."""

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
    assert_prepared_environment,
    build_source_wheel,
    digest,
    install_candidate,
    normalize_sdist,
    package_listing,
    read_evidence,
    source_file_identity,
    source_inventory,
)

from operations.release.qualify import unpack_source


def project_version(source: Path) -> str:
    project = tomllib.loads((source / "pyproject.toml").read_text())["project"]

    if (project["name"] != "nmr-diagnostics") or (project["dependencies"] != []):
        raise ValueError("The diagnostics release must remain dependency-free")

    version = project["version"]

    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError("The diagnostics release requires a stable version")

    return version


def build(*, source: Path, output: Path, revision: str, builder_python: Path, environment_evidence: Path) -> None:
    evidence = read_evidence(environment_evidence)

    assert_prepared_environment(evidence=evidence, role='diagnostics-backend')
    version = project_version(source)
    prefix = "nmr_diagnostics-" + version

    with tempfile.TemporaryDirectory(prefix="diagnostics-build-") as temporary:
        scratch = Path(temporary)
        python = builder_python
        staged = build_source_wheel(source=source, staged_source=scratch / "source", python=python, output=output)

        subprocess.run(
            [str(python), "-I", "-B", str(Path(__file__).with_name("build_sdist.py")), str(output)],
            cwd=staged,
            check=True,
            env=os.environ | {"SOURCE_DATE_EPOCH": "315532800"},
        )

    sdist = output / (prefix + ".tar.gz")

    normalize_sdist(sdist)
    wheel = output / (prefix + "-py3-none-any.whl")

    (metadata, listing) = package_listing(
        wheel,
        version,
        distribution="nmr_diagnostics",
        tag="nmr-diagnostics-v" + version
    )

    (output / (wheel.name + ".metadata")).write_bytes(metadata)
    (output / (prefix + "-simple.html")).write_bytes(listing)
    files = sorted(output.iterdir())
    record = output / (prefix + "-release.json")

    record.write_text(
        json.dumps(
            {
                "source_revision": revision,
                "build_lock_sha256": evidence["diagnostics-backend"]["lock_sha256"],
                "source_files": source_inventory(source),
                "files": {
                    path.name: digest(path)
                    for path in files
                },
            },
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )

    (output / (prefix + "-sha256.json")).write_text(
        json.dumps({
            path.name: digest(path)
            for path in [*files, record]
        }, sort_keys=True, indent=2) + "\n"
    )


def installed_tests(*, wheel: Path, source: Path, scratch: Path, prepared_python: Path) -> None:
    python = install_candidate(
        candidate_wheel=wheel,
        runtime_root=scratch / 'installed',
        prepared_python=prepared_python
    )

    # Tests are committed inputs, while the producer imports only the installed
    # wheel. Isolated Python ignores source overlays and the caller's PYTHONPATH.
    subprocess.run(
        [
            str(python),
            "-I",
            "-B",
            "-c",
            "\n".join(
                (
                    "import pathlib, sys, unittest, nmr_diagnostics",
                    "assert pathlib.Path(nmr_diagnostics.__file__).is_relative_to(sys.prefix)",
                    "sys.path.insert(0, sys.argv[1])",
                    "suite = unittest.defaultTestLoader.loadTestsFromNames(['test_core', 'test_codec'])",
                    "result = unittest.TextTestRunner(verbosity=2).run(suite)",
                    "raise SystemExit(not result.wasSuccessful())",
                )
            ),
            str(source / "tests"),
        ],
        check=True,
    )


def artifacts(
    *,
    source: Path,
    output: Path,
    revision: str,
    builder_python: Path,
    environment_evidence: Path,
    proof: Path
) -> None:
    evidence = read_evidence(environment_evidence)

    assert_prepared_environment(evidence=evidence, role='diagnostics-backend')
    version = project_version(source)
    prefix = "nmr_diagnostics-" + version
    wheel = output / (prefix + "-py3-none-any.whl")
    record = json.loads((output / (prefix + "-release.json")).read_text())

    if (
        (record["source_revision"] != revision) or
        (record["source_files"] != source_inventory(source)) or
        (record["build_lock_sha256"] != evidence["diagnostics-backend"]["lock_sha256"])
    ):
        raise ValueError("Diagnostics artifacts do not identify the captured source")

    expected_names = {wheel.name, wheel.name + ".metadata", prefix + ".tar.gz", prefix + "-simple.html"}

    if set(record["files"]) != expected_names:
        raise ValueError("Diagnostics artifact inventory differs from the release profile")

    for (name, checksum) in record["files"].items():
        if digest(output / name) != checksum:
            raise ValueError("Diagnostics artifact hash differs from its release record")

    manifest = json.loads((output / (prefix + "-sha256.json")).read_text())

    if manifest != {name: digest(output / name) for name in [*expected_names, prefix + "-release.json"]}:
        raise ValueError("Diagnostics checksum manifest differs from the exact artifacts")

    if {path.name for path in output.iterdir()} != {*manifest, prefix + "-sha256.json"}:
        raise ValueError("Diagnostics release contains unexpected or missing artifacts")

    (metadata, listing) = package_listing(
        wheel,
        version,
        distribution="nmr_diagnostics",
        tag="nmr-diagnostics-v" + version
    )

    if (
        ((output / (wheel.name + ".metadata")).read_bytes() != metadata) or
        (
            (output / (prefix + "-simple.html")).read_bytes() != listing
        )
    ):
        raise ValueError("Diagnostics discovery metadata differs from the issued wheel")

    payload = {
        name.removeprefix("src/"): (source / name).read_bytes()
        for name in record["source_files"]
        if name.startswith("src/")
    }

    with zipfile.ZipFile(wheel) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError("Diagnostics wheel contains duplicate members")

        if {name for name in archive.namelist() if name.startswith("nmr_diagnostics/")} != set(payload):
            raise ValueError("Diagnostics wheel runtime inventory differs from captured source")

        for (name, content) in payload.items():
            if archive.read(name) != content:
                raise ValueError("Diagnostics wheel runtime bytes differ from captured source")

    proof.mkdir(parents=True)
    scratch = proof

    extracted = unpack_source(output / (prefix + ".tar.gz"), scratch / "sdist", version, distribution="nmr_diagnostics")

    generated = {"PKG-INFO", "setup.cfg"} | {
        ("src/nmr_diagnostics.egg-info/" + name)
        for name in ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "top_level.txt")
    }

    if set(source_inventory(extracted)) != (set(record["source_files"]) | generated):
        raise ValueError("Diagnostics source archive contains unexpected or missing files")

    for (name, identity) in record["source_files"].items():
        if source_file_identity(extracted / name) != identity:
            raise ValueError("Diagnostics source distribution lost a captured source file")

    rebuilt = scratch / "rebuilt"

    rebuilt.mkdir()
    python = builder_python

    build_source_wheel(source=extracted, staged_source=scratch / "rebuild-source", python=python, output=rebuilt)

    if (rebuilt / wheel.name).read_bytes() != wheel.read_bytes():
        raise ValueError("Diagnostics source distribution does not reproduce the issued wheel")

    (proof / 'diagnostics-proof.json').write_text(
        json.dumps(
            {
                'version': version,
                'revision': revision,
                'manifest_sha256': digest(output / (prefix + '-sha256.json')),
                'hashes': {
                    artifact.name: digest(artifact)
                    for artifact in output.iterdir()
                },
            },
            sort_keys=True,
            indent=2,
        )
        + '\n'
    )


def installed(*, source: Path, output: Path, proof: Path, runtime_root: Path, prepared_python: Path) -> None:
    version = project_version(source)
    wheel_name = f'nmr_diagnostics-{version}-py3-none-any.whl'

    runtime_root.mkdir(parents=True)

    for (candidate, directory) in (
        (output / wheel_name, runtime_root / 'original'),
        (proof / 'rebuilt' / wheel_name, runtime_root / 'rebuilt'),
    ):
        directory.mkdir()
        installed_tests(wheel=candidate, source=source, scratch=directory, prepared_python=prepared_python)


def seal(*, output: Path, proof: Path) -> None:
    recorded = json.loads((proof / 'diagnostics-proof.json').read_text())
    actual = {artifact.name: digest(artifact) for artifact in output.iterdir()}

    if actual != recorded['hashes']:
        raise ValueError('Diagnostics artifacts changed during installed qualification')

    for artifact in sorted(output.iterdir()):
        print('QUALIFIED_SHA256', digest(artifact), artifact.name, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('action', choices=('build', 'artifacts', 'installed', 'seal'))
    parser.add_argument('--output', required=True, type=Path)

    for option in ('source', 'builder-python', 'environment-evidence', 'proof', 'runtime-root', 'prepared-python'):
        parser.add_argument('--' + option, type=Path)

    parser.add_argument('--revision')
    args = parser.parse_args()

    if args.action == 'build':
        build(
            source=args.source,
            output=args.output,
            revision=args.revision,
            builder_python=args.builder_python,
            environment_evidence=args.environment_evidence,
        )
    elif args.action == 'artifacts':
        artifacts(
            source=args.source,
            output=args.output,
            revision=args.revision,
            builder_python=args.builder_python,
            environment_evidence=args.environment_evidence,
            proof=args.proof,
        )
    elif args.action == 'installed':
        installed(
            source=args.source,
            output=args.output,
            proof=args.proof,
            runtime_root=args.runtime_root,
            prepared_python=args.prepared_python,
        )
    else:
        seal(output=args.output, proof=args.proof)


if __name__ == '__main__':
    main()
