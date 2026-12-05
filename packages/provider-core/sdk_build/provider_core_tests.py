"""Exercise installed candidate SDK and actual standalone consumer artifacts.

The shell chooses a complete native/API/qualification image. This program adds
only candidate application/test wheels, never a dependency graph.
"""

from tools.container_guard import require_container

require_container()

import argparse
import pathlib
import re
import shutil
import subprocess
import tempfile
import tomllib
from typing import Literal

from type_requirements import require_instance
from tools.adapters.pip_install import check_environment_command, pip_command

from sdk_build.core_environment import (
    TYPE_REQUIREMENTS_SOURCE,
    assert_prepared_environment,
    build_source_wheel,
    install_candidate,
    read_evidence,
)


def _discover_projects(*, project_root: pathlib.Path) -> list[tuple[pathlib.Path, str, str]]:
    projects = []
    names = set()

    for metadata in sorted(project_root.glob("*/pyproject.toml")):
        project = tomllib.loads(metadata.read_text())["project"]
        distribution_name = project["name"]
        distribution_version = project["version"]

        require_instance(distribution_name, str)

        if not re.fullmatch(pattern := r"[a-z0-9]+(?:-[a-z0-9]+)*", distribution_name):
            raise ValueError(f"{metadata.parent.name=}: {distribution_name=} does not follow {pattern=}")

        # todo: separate
        if (distribution_name == "provider-core") or (distribution_name in names):
            raise ValueError(
                f"Cannot install project {distribution_name=}: distribution "
                f"names must be unique and must not shadow provider-core."
            )

        require_instance(distribution_version, str)

        # todo: format like elsewhere
        if (
            re.fullmatch(
                r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)",
                distribution_version,
            )
            is None
        ):
            raise ValueError(f"Cannot install project {distribution_name=}: a three-part version is required.")

        names.add(distribution_name)
        projects.append((metadata.parent, distribution_name, distribution_version))

    if not (projects):
        raise ValueError(f"No standalone projects found under {project_root=}")

    return projects


def _discover_mocks(*, mocks_root: pathlib.Path) -> list[tuple[pathlib.Path, str, str]]:
    projects = _discover_projects(project_root=mocks_root)

    for (source, distribution_name, _) in projects:
        project = tomllib.loads((source / "pyproject.toml").read_text())["project"]

        if not distribution_name.startswith("mock-"):
            raise ValueError(f"A scientific stand-in distribution must start with mock-; {distribution_name=}")

        if not (project["dependencies"] == []):
            raise ValueError(f"Library stand-ins must remain dependency-free; {source=}")

        if (source / "requirements.lock").exists():
            raise ValueError(f"A dependency-free stand-in cannot install a dependency lock; {source=}")

    return projects


def _candidate_examples(source: pathlib.Path, destination: pathlib.Path, core_version: str) -> pathlib.Path:
    """Qualify unchanged example code against the candidate, not its release pin."""

    if source.is_symlink():
        raise ValueError(f"Cannot stage example source: {source=} is a symlink")

    shutil.copytree(source, destination, symlinks=True)

    for entry in destination.rglob('*'):
        if entry.is_symlink():
            raise ValueError(f"Cannot stage example source: {entry=} is a symlink")

    for metadata in sorted(destination.glob('*/pyproject.toml')):
        original = metadata.read_text()
        expected = tomllib.loads(original)
        dependencies = expected['project']['dependencies']

        sdk_pins = [
            pin
            for pin in dependencies
            if re.fullmatch(r'provider-core(?:\[api\])?==[0-9]+\.[0-9]+\.[0-9]+', pin)
        ]

        if len(sdk_pins) != 1:
            raise ValueError(f"Cannot qualify {metadata=}: declare exactly one pinned provider-core dependency, optionally with the api extra; {dependencies=}")

        released_pin = sdk_pins[0]
        candidate_pin = released_pin.partition('==')[0] + '==' + core_version
        expected['project']['dependencies'] = [(candidate_pin if pin == released_pin else pin) for pin in dependencies]

        # Use TOML's own interpretation to locate the dependency literal; the
        # same pin may also appear in comments or descriptive metadata.
        for occurrence in re.finditer(re.escape(released_pin), original):
            projected = original[: occurrence.start()] + candidate_pin + original[occurrence.end() :]

            if tomllib.loads(projected) == expected:
                break
        else:
            raise ValueError(f"Cannot project the candidate SDK into {metadata=}: no dependency literal can be changed without altering other metadata")

        metadata.write_text(projected)
        print(f"Example candidate dependency: {metadata.parent.name}: {released_pin} -> {candidate_pin}", flush=True)

    return destination


def _discover_examples(
    examples: pathlib.Path,
    core_version: str,
    *,
    mock_dependencies: frozenset[str],
) -> list[tuple[pathlib.Path, str, str]]:
    projects = _discover_projects(project_root=examples)
    mock_names = {dependency.split("==")[0] for dependency in mock_dependencies}

    for (source, distribution_name, _) in projects:
        project = tomllib.loads((source / "pyproject.toml").read_text())["project"]

        if distribution_name in mock_names:
            raise ValueError(f"An example cannot replace a scientific stand-in; {distribution_name=}")

        dependencies = project["dependencies"]

        sdk_dependencies = {
            f"provider-core=={core_version}",  # machine-string: package installer parses the exact core-version requirement
            f"provider-core[api]=={core_version}",  # machine-string: package installer parses the exact API-extra requirement
        }

        selected_sdk_dependencies = sdk_dependencies.intersection(dependencies)

        if not (len(selected_sdk_dependencies) == 1):
            raise ValueError(f"Example must require exactly the candidate SDK or its API extra; {dependencies=}")

        # Complete qualification intent supplies every external dependency.
        # pip check after each no-deps artifact install admits its actual metadata.

    return projects


def _build_and_install_project(
    *,
    root: pathlib.Path,
    source: pathlib.Path,
    distribution_name: str,
    distribution_version: str,
    builder_python: pathlib.Path,
    python: pathlib.Path,
) -> None:
    project_output = root / "release"

    project_output.mkdir(parents=True)

    project_metadata = tomllib.loads((source / "pyproject.toml").read_text())
    bundled_sources = {}

    if ("tool" in project_metadata) and ("provider-tools" in project_metadata["tool"]):
        destination = pathlib.Path(project_metadata["tool"]["provider-tools"]["type-requirements"])
        bundled_sources[destination] = TYPE_REQUIREMENTS_SOURCE

    build_source_wheel(
        source=source,
        staged_source=root / "source",
        python=builder_python,
        output=project_output,
        bundled_sources=bundled_sources,
    )

    wheel_distribution_name = distribution_name.replace("-", "_")

    project_wheel = (
        project_output / f"{wheel_distribution_name}-{distribution_version}-py3-none-any.whl"
    )  # machine-string: installer resolves this exact project artifact filename

    if (
        (set(project_output.iterdir()) != {project_wheel}) or
        (not project_wheel.is_file()) or
        project_wheel.is_symlink()
    ):
        raise ValueError(f"Project {distribution_name=} did not produce its one expected wheel.")

    subprocess.run(
        [*pip_command(python), 'install', '--no-index', '--no-deps', '--no-cache-dir', str(project_wheel)],
        check=True
    )

    subprocess.run(check_environment_command(python), check=True)


def _run_installed_suite(
    *,
    python: pathlib.Path,
    staged_test_root: pathlib.Path,
    selection: str,
    patterns: tuple[str, ...],
) -> None:
    test_process = subprocess.run(
        [
            str(python),  # Use the SDK's installed test environment
            "-I",  # Ignore PYTHON* settings and the user site
            "-B",  # Suppress bytecode writes
            str(staged_test_root / "tests/run_suite.py"),  # Discover tests from the staged suite
            selection,  # Choose the unit, contract, integration, or native suite
            *patterns,  # Apply the caller's filename selection
        ],
        cwd=staged_test_root,  # Run against the staged suite rather than the checkout
        check=False,  # Translate the suite's return code into its named failure
    )

    if test_process.returncode:
        raise SystemExit(
            f"Installed provider-core test suite failed: {selection=}, "
            f"{test_process.returncode=}; see the failure summary or "
            f"diagnostic immediately above."
        )


def run_suite(
    *,
    suite: str,
    patterns: tuple[str, ...],
    source: pathlib.Path,
    wheel: pathlib.Path,
    runtime_root: pathlib.Path,
    prepared_python: pathlib.Path,
    builder_python: pathlib.Path,
    environment_evidence: pathlib.Path,
    role: Literal['native', 'api', 'qualification'],
    examples: pathlib.Path,
    mocks: pathlib.Path,
) -> None:
    required_role = 'native' if suite == 'native' else 'api' if suite == 'contract' else 'qualification'

    if role != required_role:
        raise ValueError(f'{suite} requires the complete {required_role} environment, received {role}')

    assert_prepared_environment(evidence=read_evidence(environment_evidence), role=role)
    runtime_root.mkdir(parents=True)

    runtime_python = install_candidate(
        candidate_wheel=wheel,
        runtime_root=runtime_root / 'environment',
        prepared_python=prepared_python
    )

    with tempfile.TemporaryDirectory(prefix='core-tests-', dir=runtime_root) as temporary:
        scratch = pathlib.Path(temporary)
        test_tree = scratch / 'run'

        shutil.copytree(source / 'tests', test_tree / 'tests')
        shutil.copyfile(pathlib.Path('/shared-test-suite.py'), test_tree / 'test_suite.py')

        if suite == "integration":
            core_version = tomllib.loads((source / "pyproject.toml").read_text())["project"]["version"]

            scientific_mocks = _discover_mocks(mocks_root=mocks)

            mock_dependencies = frozenset(
                f"{name}=={version}"  # machine-string: pip parses the exact scientific-mock version requirement
                for (_, name, version) in scientific_mocks
            )

            for (source, name, version) in scientific_mocks:
                _build_and_install_project(
                    root=scratch / "mocks" / name,
                    source=source,
                    distribution_name=name,
                    distribution_version=version,
                    builder_python=builder_python,
                    python=runtime_python,
                )

                namespace = "mock_" + name.replace("-", "_")

                shutil.copytree(source / "tests", test_tree / "tests/integration" / namespace)

            example_source = _candidate_examples(examples, scratch / 'example-inputs', core_version)

            examples = _discover_examples(
                examples=example_source,
                core_version=core_version,
                mock_dependencies=mock_dependencies,
            )

            for (source, name, version) in examples:
                _build_and_install_project(
                    root=scratch / "examples" / name,
                    source=source,
                    distribution_name=name,
                    distribution_version=version,
                    builder_python=builder_python,
                    python=runtime_python,
                )

                namespace = "example_" + name.replace("-", "_")

                example_tree = test_tree / "tests/integration" / namespace

                example_tree.mkdir()
                (example_tree / "__init__.py").touch()
                shutil.copytree(source / "tests", example_tree / "tests")

                # Deployment configuration and model data stay outside wheels.
                # Preserve their relative layout when exercising installed code.
                for directory_name in ("config", "models"):
                    directory = source / directory_name

                    if directory.is_dir():
                        shutil.copytree(
                            src=directory,
                            dst=example_tree / directory_name,
                        )

            shutil.copytree(
                example_source / "tests",
                test_tree / "tests/integration/example_contracts",
            )

        selections = ('integration', 'unit') if suite == 'fuzz' else (suite,)

        for selection in selections:
            _run_installed_suite(
                python=runtime_python,
                staged_test_root=test_tree,
                selection=selection,
                patterns=patterns
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('suite', choices=('unit', 'native', 'contract', 'integration', 'integration/delivery', 'fuzz'))
    parser.add_argument('--pattern', action='append', required=True)
    parser.add_argument('--role', choices=('native', 'api', 'qualification'), required=True)

    for option in ('source', 'wheel', 'runtime-root', 'prepared-python', 'builder-python', 'environment-evidence'):
        parser.add_argument('--' + option, required=True, type=pathlib.Path)

    parser.add_argument('--examples', type=pathlib.Path, default=pathlib.Path('/examples'))
    parser.add_argument('--mocks', type=pathlib.Path, default=pathlib.Path('/mocks'))
    args = parser.parse_args()

    run_suite(
        suite=args.suite,
        patterns=tuple(args.pattern),
        source=args.source,
        wheel=args.wheel,
        runtime_root=args.runtime_root,
        prepared_python=args.prepared_python,
        builder_python=args.builder_python,
        environment_evidence=args.environment_evidence,
        role=args.role,
        examples=args.examples,
        mocks=args.mocks,
    )


if __name__ == '__main__':
    main()
