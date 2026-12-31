"""One checked lock supplies complete, independently cached installation inputs."""

import hashlib
import os
import stat
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tools.container_guard import require_container

require_container()

from hub import complete_environment, debian, image_build  # ruffer: ignore[ruff-E402] -- Container admission.
from hub.work import read_record, write_record  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.fixtures.image_cache import prepare_installation  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- Container admission.


class InstallationLayersTests(unittest.TestCase):
    """Partition exact artifacts without solving or maintaining another lock."""

    def prepare_run(self, artifacts: list[tuple[str, bytes]]) -> Path:
        """Materialize the checked selection and its existing offline pip map."""
        operation_run = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'tmp/build'

        prepare_installation(operation_run, artifacts)

        return operation_run

    def install(self, operation_run: Path) -> None:
        """Exercise the same entry point as a build."""

        complete_environment.install_wheels(
            repository_root=operation_run.parent.parent,
            run_directory=operation_run,
            wheel_pool=operation_run / 'pool',
        )

    def test_project_wheel_requires_its_checked_source_even_with_the_same_filename_and_hash(self) -> None:
        """Relocate exactly the escaped project source, never an equivalent pool name."""
        wheel_filename = 'helper-1.0+local-py3-none-any.whl'
        digest = hashlib.sha256(b'helper').hexdigest()
        project_path = '/stage/intent/private wheels/' + wheel_filename
        wheel = {'filename': wheel_filename, 'source_path': project_path, 'sha256': digest}
        hashed_wheel = f'helper-1.0%2Blocal-py3-none-any.whl --hash=sha256:{digest}\n'

        for source_prefix in ('file:///stage/intent/private%20wheels/', 'file:///pool/', ''):
            with self.subTest(source_prefix=source_prefix):
                checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
                operation_run = checkout / 'tmp/build'
                captured_inputs = operation_run / 'inputs'
                local_wheel = captured_inputs / 'intent/private wheels' / wheel_filename

                local_wheel.parent.mkdir(parents=True)
                local_wheel.write_bytes(b'helper')
                write_record(captured_inputs / 'package.json', {'input_hashes': {'private wheels/' + wheel_filename: digest}})
                write_record(captured_inputs / 'checked.json', {'artifact_entries': [wheel]})
                write_record(captured_inputs / 'request.json', {})
                (captured_inputs / 'scratch').mkdir()
                (captured_inputs / 'scratch/selected.txt').write_text(source_prefix + hashed_wheel if source_prefix else '')

                if source_prefix.startswith('file:///stage/'):
                    complete_environment.install_wheels(repository_root=checkout, run_directory=operation_run, wheel_pool=checkout / 'pool')

                    self.assertEqual('file:///wheels/' + hashed_wheel, (captured_inputs / 'installation/portable/install.txt').read_text())
                else:
                    with self.assertRaisesRegex(ValueError, 'line 1 must identify'):
                        complete_environment.install_wheels(repository_root=checkout, run_directory=operation_run, wheel_pool=checkout / 'pool')

                    self.assertFalse((captured_inputs / 'scratch/install.txt').exists())

    def test_exact_partition_preserves_order_and_captured_wheel_bytes_without_copying(self) -> None:
        """Portable Python tags and platform tags produce disjoint complete contexts."""

        artifacts = [
            ('application-1.0+local-py3-none-any.whl', b'application'),
            ('native-1.0-cp314-abi3-manylinux_2_17_x86_64.whl', b'native'),
            ('helper-2.0-py2.py3-none-any.whl', b'helper'),
        ]

        operation_run = self.prepare_run(artifacts)
        captured_inputs = operation_run / 'inputs'

        self.install(operation_run)
        complete_lines = (captured_inputs / 'scratch/install.txt').read_text().splitlines(keepends=True)

        debian.cached(captured_inputs, capture=True)

        projection = complete_environment.installation_plan(
            # Historical records follow the requirements order even when the selection differs.
            list(reversed(read_record(captured_inputs / 'request.json')['wheels'])),
            ''.join(complete_lines),
            read_record(captured_inputs / 'os-archives.json'),
        )

        for (context_name, context) in projection.items():
            directory = (
                captured_inputs / 'os_packages'
                if context_name == 'os_packages'
                else captured_inputs / 'installation' / context_name
            )

            self.assertEqual(context['mode'], stat.S_IMODE(directory.stat().st_mode))
            self.assertEqual(set(context['files']), {path.name for path in directory.iterdir()})

            for (filename, entry) in context['files'].items():
                path = directory / filename

                self.assertEqual(entry['mode'], stat.S_IMODE(path.stat().st_mode))

                if 'text' in entry:
                    self.assertEqual(entry['text'], path.read_text())
                else:
                    self.assertEqual(entry['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

        platform_directory = captured_inputs / 'installation/platform'
        portable_directory = captured_inputs / 'installation/portable'

        self.assertEqual(complete_lines[1], (platform_directory / 'install.txt').read_text())
        self.assertEqual(complete_lines[0] + complete_lines[2], (portable_directory / 'install.txt').read_text())
        self.assertEqual(''.join(complete_lines), (captured_inputs / 'scratch/install.txt').read_text())

        for (wheel_filename, wheel_contents) in artifacts:
            layer_directory = portable_directory if wheel_filename.endswith('-none-any.whl') else platform_directory
            retained_wheel = captured_inputs / 'wheels' / wheel_filename
            layered_wheel = layer_directory / wheel_filename

            self.assertEqual(wheel_contents, layered_wheel.read_bytes())
            self.assertEqual(retained_wheel.stat().st_ino, layered_wheel.stat().st_ino)
            self.assertEqual(retained_wheel.stat().st_dev, layered_wheel.stat().st_dev)

    def test_empty_categories_still_have_valid_installation_maps(self) -> None:
        """Complete environments may contain only portable, only native or no wheels."""

        for artifacts in (
            [],
            [('helper-1.0-py3-none-any.whl', b'helper')],
            [('native-1.0-cp314-cp314-linux_x86_64.whl', b'native')],
        ):
            with self.subTest(artifacts=artifacts):
                operation_run = self.prepare_run(artifacts)

                self.install(operation_run)

                for layer_name in ('platform', 'portable'):
                    self.assertTrue((operation_run / 'inputs/installation' / layer_name / 'install.txt').is_file())

    def test_incomplete_duplicate_extra_or_mismatched_maps_fail_before_context_creation(self) -> None:
        """No usable partial layer may hide a discrepancy in the complete selection."""

        for discrepancy in ('missing', 'duplicate', 'extra', 'hash'):
            with self.subTest(discrepancy=discrepancy):
                operation_run = self.prepare_run([('helper-1.0-py3-none-any.whl', b'helper')])
                requirements_path = operation_run / 'inputs/scratch/selected.txt'
                original_requirements = requirements_path.read_text()

                requirements_path.write_text(
                    {
                        'missing': '',
                        'duplicate': original_requirements * 2,
                        'extra': original_requirements
                        + 'file:///pool/unselected.whl --hash=sha256:'
                        + 'f' * 64
                        + '\n',
                        'hash': original_requirements.replace(hashlib.sha256(b'helper').hexdigest(), 'f' * 64),
                    }[discrepancy]
                )

                with self.assertRaisesRegex(ValueError, 'Cannot relocate Wheelhouse requirements'):
                    self.install(operation_run)

                with self.assertRaisesRegex(ValueError, 'Cannot prepare installation layers'):
                    complete_environment.installation_plan(
                        read_record(operation_run / 'inputs/request.json')['wheels'],
                        requirements_path.read_text().replace('file:///pool/', 'file:///wheels/'),
                        {},
                    )

                self.assertFalse((operation_run / 'inputs/installation').exists())

    def test_portable_updates_leave_platform_inputs_identical_and_native_updates_change_them(self) -> None:
        """The cache inputs follow actual artifact changes rather than whole-lock bytes."""
        observed_platform_inputs = []

        for (portable_version, native_contents) in (('1.0', b'native'), ('2.0', b'native'), ('2.0', b'changed native')):
            operation_run = self.prepare_run(
                [
                    (f'application-{portable_version}-py3-none-any.whl', portable_version.encode()),
                    ('native-1.0-cp314-cp314-linux_x86_64.whl', native_contents),
                ]
            )

            self.install(operation_run)
            platform_directory = operation_run / 'inputs/installation/platform'

            observed_platform_inputs.append({path.name: path.read_bytes() for path in platform_directory.iterdir()})

        self.assertEqual(observed_platform_inputs[0], observed_platform_inputs[1])
        self.assertNotEqual(observed_platform_inputs[1], observed_platform_inputs[2])

    def test_bake_uses_independent_contexts_derived_by_the_common_owner(self) -> None:
        """The stable installation has no input path to portable wheel bytes."""
        operation_run = self.prepare_run([])
        captured_inputs = operation_run / 'inputs'

        write_record(captured_inputs / 'package.json', {'base-id': 'sha256:' + 'a' * 64})
        write_record(captured_inputs / 'base-observed', {'id': 'sha256:' + 'a' * 64, 'os': 'linux', 'architecture': 'amd64'})
        (captured_inputs / 'python.Dockerfile').write_bytes((ROOT / 'host/images/python.Dockerfile').read_bytes())
        image_build.environment_plan(operation_run, 'fixture')
        contexts = read_record(captured_inputs / 'bake.json')['target']['fixture']['contexts']

        self.assertEqual(str(captured_inputs / 'installation/platform'), contexts['platform_wheels'])
        self.assertEqual(str(captured_inputs / 'installation/portable'), contexts['portable_wheels'])
        self.assertNotIn('wheels', contexts)
        self.assertNotIn('installation', contexts)

        write_record(captured_inputs / 'base-observed', {'id': 'sha256:' + 'b' * 64, 'os': 'linux', 'architecture': 'amd64'})

        with self.assertRaisesRegex(ValueError, 'inspected image differs'):
            image_build.environment_plan(operation_run, 'fixture')


class EnvironmentPlanTests(unittest.TestCase):
    def test_plan_derivation_preserves_inputs_and_needs_no_filesystem(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            captured_inputs = Path(directory) / 'absent/inputs'

            application = {
                'context': 'source',
                'dockerfile': 'source/Dockerfile',
                'contexts': {},
                'args': {'MODEL': 'fixed'},
            }

            checked_environment = (
                {'base-id': 'sha256:' + 'a' * 64, 'resolver': 'declared', 'resolver-id': 'sha256:' + 'b' * 64},
                {'id': 'sha256:' + 'a' * 64, 'os': 'linux', 'architecture': 'amd64'},
            )

            for (captured_target, environment, resolver, expected_targets) in (
                (application, None, False, {'fixture'}),
                (None, checked_environment, False, {'fixture'}),
                (application, checked_environment, False, {'fixture', 'fixture-environment'}),
                (None, checked_environment, True, {'resolver'}),
            ):
                with self.subTest(
                    environment=(environment is not None),
                    application=(captured_target is not None),
                    resolver=resolver
                ):
                    original_target = deepcopy(captured_target)

                    targets = image_build._environment_targets(
                        captured_inputs,
                        'fixture',
                        captured_target=captured_target,
                        checked_environment=environment,
                        resolver=resolver,
                    )

                    self.assertEqual(expected_targets, set(targets))
                    self.assertEqual(original_target, captured_target)
                    self.assertFalse(captured_inputs.parent.exists())

                    for target in targets.values():
                        self.assertEqual('none', target['network'])
                        self.assertIs(False, target['pull'])

                    if environment is not None:
                        environment_name = (
                            'resolver' if resolver else 'fixture-environment' if captured_target else 'fixture'
                        )

                        environment_target = targets[environment_name]

                        self.assertEqual(['linux/amd64'], environment_target['platforms'])
                        self.assertEqual(checked_environment[0]['base-id'], environment_target['args']['PYTHON_BASE'])
                        self.assertEqual(str(captured_inputs / 'python.Dockerfile'), environment_target['dockerfile'])

                    if (environment is not None) and (captured_target is not None):
                        self.assertEqual('target:fixture-environment', targets['fixture']['contexts']['environment'])
                        self.assertEqual('fixed', targets['fixture']['args']['MODEL'])

    def test_application_cannot_replace_the_checked_platform_or_environment(self) -> None:
        checked_environment = (
            {'base-id': 'sha256:' + 'a' * 64},
            {'id': 'sha256:' + 'a' * 64, 'os': 'linux', 'architecture': 'amd64'},
        )

        for application in (
            {'contexts': {}, 'platforms': ['linux/arm64']},
            {'contexts': {'environment': 'docker-image://unrelated'}},
        ):
            with self.subTest(application=application), self.assertRaises(ValueError):
                image_build._environment_targets(
                    Path('/absent/inputs'),
                    'fixture',
                    captured_target=application,
                    checked_environment=checked_environment,
                )


class ImageQualificationCandidateTests(unittest.TestCase):
    """Reject mixed or uncommitted candidate owners before engine dispatch."""

    def test_dirty_owner_chain_stops_before_loading_or_dispatching_helpers(self) -> None:
        """A recorded HEAD must describe the code used by the native proof."""

        with tempfile.TemporaryDirectory() as directory_name:
            checkout_root = Path(directory_name)
            script = checkout_root / 'host/tools/image_identity_test.sh'

            script.parent.mkdir(parents=True)
            script.write_bytes((ROOT / 'host/tools/image_identity_test.sh').read_bytes())

            rejected = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed Bash entrypoint and owned fixture paths.
                [
                    '/bin/bash',
                    '-c',
                    r'''git() {
    if [[ $3 == status ]]; then
        if [[ " $* " == *" packages/provider-core/src "* ]]; then
            printf '%s\n' ' M packages/provider-core/src/provider_core/defaults.toml'
        fi
    else
        printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    fi
}
export -f git
exec /bin/bash "$1"
''',
                    'candidate-proof-fixture',
                    str(script),
                ],
                env=os.environ
                | {
                    'HUB_RELEASE_ROOT': str(checkout_root / 'released'),
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )

            self.assertEqual(2, rejected.returncode, rejected.stderr)
            self.assertIn('must remain committed and unchanged', rejected.stderr)
            self.assertNotIn('No such file', rejected.stderr)
            self.assertFalse((checkout_root / 'tmp').exists())
