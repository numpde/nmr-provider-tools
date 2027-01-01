"""Fault the production cleanup owner with an offline engine protocol fixture."""

import hashlib
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from acquisition_tool import context  # ruffer: ignore[ruff-E402] -- Container admission.
from hub import artifacts, image_build, image_identity  # ruffer: ignore[ruff-E402] -- Container admission.

from hub.work import (  # ruffer: ignore[ruff-E402] -- Container admission.
    allocate_run,
    complete_run,
    clean_runs,
    directory_lease,
    publish_images,
    read_record,
    write_record,
)

from tests.repository.fixtures.image_cache import prepare_installation  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.fixtures.hub import fixture_docker, issued_hub  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- Container admission.


class CheckerOperationTests(unittest.TestCase):
    def test_host_maintenance_preserves_the_release_pin_without_copying_worker_inputs(self) -> None:
        """Engine maintenance and delivery retirement retain the same identity with different inputs."""
        hub_environment = issued_hub(self, self.directory)
        release_pin = json.loads(hub_environment['HUB_RELEASE_PIN'])

        with patch.dict(os.environ, hub_environment):
            for (operation_name, profile_name, output_name, needs_copy) in (
                ('cache-gc', 'engine', 'result.json', False),
                ('retire', 'images', 'retirement.json', False),
                ('retire', 'delivery', 'result.json', True),
            ):
                operation_run = allocate_run(
                    self.directory,
                    operation_name,
                    {'profile': profile_name, 'engine': 'unix:///fixture.sock', 'dependencies': []},
                    output_name,
                )

                request_path = operation_run / 'inputs/request.json'

                image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

                run_request = read_record(request_path)

                self.assertEqual(release_pin, run_request['hub'])
                tool_copy = operation_run / 'inputs/hub'

                self.assertEqual(needs_copy, tool_copy.exists())

                if needs_copy:
                    image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)
                else:
                    tool_copy.touch()

                    with self.assertRaises(ValueError) as unexpected_copy:
                        image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

                    self.assertIn(str(tool_copy), str(unexpected_copy.exception))
                    tool_copy.unlink()

                prior_pin = release_pin | {'archive_sha256': '0' * 64}

                write_record(request_path, run_request | {'hub': prior_pin})

                with self.assertRaises(ValueError) as pin_conflict:
                    image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

                self.assertIn(str(request_path), str(pin_conflict.exception))
                self.assertIn(str(self.directory / 'hub/release.json'), str(pin_conflict.exception))
                self.assertEqual(prior_pin, read_record(request_path)['hub'])

    def test_engine_maintenance_rejects_changed_tools_before_recording_the_pin(self) -> None:
        """A tool can change after the command acquires its release lease."""
        hub_environment = issued_hub(self, self.directory)
        shared_tool = pathlib.Path(hub_environment['HUB_RELEASE_ROOT']) / 'tools/container_operation.sh'

        shared_tool.write_bytes(bytes(shared_tool.stat().st_size))

        for (operation_name, profile_name, output_name) in (
            ('cache-gc', 'engine', 'result.json'),
            ('retire', 'images', 'retirement.json'),
        ):
            with self.subTest(operation=operation_name), patch.dict(os.environ, hub_environment):
                operation_run = allocate_run(
                    self.directory,
                    operation_name,
                    {'profile': profile_name, 'engine': 'unix:///fixture.sock', 'dependencies': []},
                    output_name,
                )

                request_path = operation_run / 'inputs/request.json'
                original_request = request_path.read_bytes()

                with self.assertRaises(ValueError) as tool_mismatch:
                    image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

                self.assertIn(shared_tool.name, str(tool_mismatch.exception))
                self.assertEqual(original_request, request_path.read_bytes())

    def test_cache_gc_cannot_write_a_pin_through_redirected_inputs(self) -> None:
        """Validate where the request lives even when no worker files will be written."""
        hub_environment = issued_hub(self, self.directory)

        operation_run = allocate_run(
            self.directory,
            'cache-gc',
            {'profile': 'engine', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'result.json',
        )

        captured_inputs = operation_run / 'inputs'
        hub_link = captured_inputs / 'hub'
        redirected_inputs = self.directory / 'outside'

        hub_link.symlink_to(redirected_inputs)

        with patch.dict(os.environ, hub_environment), self.assertRaisesRegex(ValueError, 'canonical'):
            image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

        hub_link.unlink()
        captured_inputs.rename(redirected_inputs)
        captured_inputs.symlink_to(redirected_inputs)

        with patch.dict(os.environ, hub_environment), self.assertRaisesRegex(ValueError, 'canonical'):
            image_build.capture_hub(repository_root=self.directory, operation_run=operation_run)

        self.assertNotIn('hub', read_record(redirected_inputs / 'request.json'))

    def test_test_environment_build_requires_exclusive_checkout(self) -> None:
        """A package-only test is a writer even when invoked directly by a consumer."""
        release = pathlib.Path(issued_hub(self, self.directory)['HUB_RELEASE_ROOT'])
        # Replace only Compose discovery in a private copy. The checker mounts
        # its temporary directory noexec and the issued owner stays untouched.
        bundle = self.directory / 'test-host'
        shutil.copytree(release, bundle)
        with (bundle / 'tools/operator.sh').open('a') as adapter:
            adapter.write("""\nprovider_declaration() { echo '{"x-build-targets":{"contracts":{"x-package":{}}}}'; }\n""")

        with directory_lease(self.directory, exclusive=False):
            result = subprocess.run(
                ['bash', str(bundle / 'tools/test.sh'), str(self.directory),
                 'unix:///fixture.sock', 'contracts', 'operator', 'test*.py', '1'],
                env=self.environment | {'REPRO_WHEELHOUSE': str(self.directory)},
                capture_output=True, text=True, timeout=10, check=False,
            )

        self.assertEqual(75, result.returncode, result.stderr)
        self.assertIn('exclusive checkout lease', result.stderr)
        self.assertFalse(list((self.directory / 'tmp').glob('*_test*')))

    def test_shared_reader_cannot_build_after_declaration_changes(self) -> None:
        """Even a stale preflight cannot reach Docker with a shared lease."""
        result = subprocess.run(
            ['bash', '-euc', '''
source "$1/image_lifecycle.sh"
source "$1/image_build.sh"
image_lifecycle_lock shared "$2"
operation_record_run=$2
image_build_run provider
''', 'bash', str(ROOT / 'host/tools'), str(self.directory)],
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn('exclusive checkout lease', result.stderr)
        self.assertFalse((self.directory / 'inputs').exists())

    def test_image_declarations_support_direct_snapshot_and_retrying_callers(self) -> None:
        """Reuse one complete declaration without mixing live and captured recipes."""
        release_root = issued_hub(self, self.directory)['HUB_RELEASE_ROOT']
        engine_script = self.directory / 'declaration-engine.py'

        engine_script.write_text(r'''
import json, os, pathlib, sys
arguments = sys.argv[1:]
with pathlib.Path(os.environ['DECLARATION_TRACE']).open('a') as trace:
    trace.write(json.dumps(arguments) + '\n')
if arguments[0] == 'compose':
    failure = pathlib.Path(os.environ['DECLARATION_FAILURE'])
    if failure.exists():
        failure.unlink()
        print('{incomplete')
        raise SystemExit(23)
declaration = json.loads(pathlib.Path(arguments[arguments.index('-f') + 1]).read_text())
if arguments[0] == 'compose':
    print(json.dumps(declaration))
else:
    profile = arguments[-1]
    print(json.dumps({'target': {profile: declaration['x-build-targets'][profile]['build']}}))
''')

        program = r'''set -euo pipefail
source "$1/tools/image_build.sh"
operation_project_root=$2 operation_record_run=$3
engine=("$4" "$5")
operation_call() { shift 3; "$@"; }
if [[ $6 == retry ]]; then
    if image_current_inputs worker; then exit 97; else [[ $? == 23 ]]; fi
    [[ ! -e $operation_record_run/inputs/images.json ]]
fi
for profile in worker observer; do
    if [[ $6 == snapshot ]]; then image_current_inputs "$profile" "$7";
    else image_current_inputs "$profile"; fi
done
'''

        for scenario in ('direct', 'snapshot', 'retry'):
            with self.subTest(scenario=scenario):
                case = self.directory / scenario
                live = case / 'live'
                snapshot = case / 'snapshot'
                run = case / 'run'
                inputs = run / 'inputs'

                inputs.mkdir(parents=True)

                for (source, dockerfile) in ((live, 'live.Dockerfile'), (snapshot, 'snapshot.Dockerfile')):
                    declaration = {
                        'x-build-targets': {
                            profile: {'build': {'context': '.', 'dockerfile': dockerfile}}
                            for profile in ('worker', 'observer')
                        }
                    }

                    (source / 'compose').mkdir(parents=True)
                    (source / 'compose/images.yaml').write_text(json.dumps(declaration))

                if scenario == 'snapshot':
                    (inputs / 'images.json').write_text(json.dumps(declaration))

                failure = case / 'fail-capture'

                if scenario == 'retry':
                    failure.touch()

                trace = case / 'engine.jsonl'

                completed = subprocess.run(
                    [
                        '/bin/bash',
                        '-c',
                        program,
                        'declaration-capture',
                        release_root,
                        str(live),
                        str(run),
                        sys.executable,
                        str(engine_script),
                        scenario,
                        str(snapshot),
                    ],
                    env=os.environ | {'DECLARATION_TRACE': str(trace), 'DECLARATION_FAILURE': str(failure)},
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=15,
                )

                self.assertEqual(0, completed.returncode, completed.stderr)
                commands = [json.loads(line) for line in trace.read_text().splitlines()]

                self.assertEqual(
                    {'direct': 1, 'snapshot': 0, 'retry': 2}[scenario],
                    sum(
                        (command[0] == 'compose')
                        for command in commands
                    ),
                )

                source = snapshot if scenario == 'snapshot' else live

                for profile in ('worker', 'observer'):
                    target = read_record(inputs / f'image-selection/{profile}/target.json')['target'][profile]

                    self.assertEqual(f'{source.name}.Dockerfile', target['dockerfile'])

                self.assertFalse((inputs / 'images.json.partial').exists())

    def test_test_image_admission_matches_selection_before_recording(self) -> None:
        """An inspected ID must match the selection, leaving the result intact on rejection."""
        selected_image_id = 'sha256:' + 'a' * 64
        initial_record = {'source_sha256': 'c' * 64}

        for observed_digest in ('a', 'b'):
            with self.subTest(observed_digest=observed_digest):
                operation_run = self.directory / observed_digest
                captured_inputs = operation_run / 'inputs'

                captured_inputs.mkdir(parents=True)
                (captured_inputs / 'test-image.id').write_text(selected_image_id + '\n')
                write_record(captured_inputs / 'test-image.json', {'id': 'sha256:' + observed_digest * 64})
                write_record(operation_run / 'tests.json', initial_record)

                if observed_digest == 'a':
                    image_build.record_test_image(operation_run)

                    self.assertEqual(
                        initial_record | {'image': selected_image_id},
                        read_record(operation_run / 'tests.json')
                    )
                else:
                    original_record_bytes = (operation_run / 'tests.json').read_bytes()

                    with self.assertRaises(ValueError) as admission_rejection:
                        image_build.record_test_image(operation_run)

                    self.assertIn(f'{selected_image_id=}', str(admission_rejection.exception))
                    self.assertIn('observed_image_id=', str(admission_rejection.exception))
                    self.assertEqual(original_record_bytes, (operation_run / 'tests.json').read_bytes())

    def test_subshell_dispatch_is_refused_before_effects_and_parent_remains_usable(self) -> None:
        """Command substitution, grouping and backgrounding cannot lose owner facts."""

        program = r'''set -euo pipefail
source "$1/host/tools/container_operation.sh"
operation_begin --host "$2"
child_effect=$2/child-effect
child_dispatch() {
    operation_call 'forbidden child dispatch' untimed stdio bash -c 'printf child > "$1"' bash "$child_effect"
}
case "$3" in
    substitution) if captured=$(child_dispatch); then exit 97; else child_status=$?; fi ;;
    grouping) if (child_dispatch); then exit 97; else child_status=$?; fi ;;
    background) child_dispatch & child_pid=$!; if wait "$child_pid"; then exit 97; else child_status=$?; fi ;;
esac
[[ $child_status == 2 ]]
operation_call 'parent dispatch' untimed stdio bash -c 'printf parent > "$1"' bash "$2/parent-effect"
'''

        for invocation_form in ('substitution', 'grouping', 'background'):
            with self.subTest(invocation_form=invocation_form), tempfile.TemporaryDirectory() as directory_name:
                checkout_root = pathlib.Path(directory_name)

                rejected = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed host-only owner and temporary fixture.
                    ['/bin/bash', '-c', program, 'owner-scope-fixture', str(ROOT), str(checkout_root), invocation_form],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )

                self.assertEqual(0, rejected.returncode, rejected.stderr)
                self.assertIn('facts must remain in the owning shell', rejected.stderr)
                self.assertFalse((checkout_root / 'child-effect').exists())
                self.assertEqual('parent', (checkout_root / 'parent-effect').read_text())

    def test_unknown_test_suite_lists_declared_choices_before_identity_probe(self) -> None:
        """Reject an unknown suite with its declared choices before identity probing."""
        operation_run = self.directory / 'unknown-suite'

        (operation_run / 'inputs').mkdir(parents=True)
        write_record(operation_run / 'inputs/test-declarations.json', {'x-test-suites': {'provider': {}}})

        suite_rejection = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed CLI and synthetic suite.
            [sys.executable, '-B', str(ROOT / 'host/hub/image_build.py'), 'test-suite', str(operation_run), 'unit'],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

        self.assertEqual(1, suite_rejection.returncode, suite_rejection.stderr)

        for diagnostic_fact in ('Cannot run tests', 'TEST_SUITE', 'unit', 'provider', 'compose/test.yml'):
            self.assertIn(diagnostic_fact, suite_rejection.stderr)

        self.assertFalse((operation_run / 'inputs/test.identity').exists())

    def test_suite_selection_preserves_authored_grants_without_expanding_unrelated_inputs(self) -> None:
        """Keep required variables and bootstrap metadata local to the selected suite."""
        inputs = self.directory / 'inputs'

        inputs.mkdir()
        selected = {'volumes': ['${TEST_CHECKOUT:?}:/workspace:ro'], 'x-identity': {'interpreter': '/python'}}
        other = {'volumes': ['${REPRO_WHEELHOUSE:?}:/wheelhouse:ro']}
        volumes = {'checkpoints': {'external': True}}
        declaration = {
            'volumes': volumes,
            'services': {'unit': {}, 'protocol': {}},
            'x-test-suites': {'unit': selected, 'protocol': other},
            'x-protocol': other,
        }

        write_record(inputs / 'test-declarations.json', declaration)
        image_build.select_test_suite(self.directory, 'unit')
        self.assertEqual(
            {'volumes': volumes, 'services': {'unit': selected}, 'x-test-suites': {'unit': selected}},
            read_record(inputs / 'test-suite.json'),
        )

    def test_suite_metadata_cannot_replace_declared_worker_grants(self) -> None:
        """A divergent service map must stop before the identity probe."""
        inputs = self.directory / 'inputs'

        inputs.mkdir()
        write_record(inputs / 'test-declarations.json', {'services': {'unit': {'read_only': True}}})
        write_record(inputs / 'test-selected.json', {'services': {'unit': {'read_only': False}}})

        with self.assertRaisesRegex(ValueError, 'services and x-test-suites differ'):
            image_build.test_identity(self.directory, 'unit')

        self.assertFalse((inputs / 'test.identity').exists())

    def test_retired_operation_shortcut_explains_explicit_recorded_form(self) -> None:
        """Retired implicit test calls fail before opening an operation scope."""

        shortcut_rejection = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed library and synthetic arguments.
            [
                '/bin/bash',
                '-c',
                'source "$1"; operation_begin "$2" legacy-profile',
                'bash',
                str(ROOT / 'host/tools/container_operation.sh'),
                str(self.directory),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

        self.assertEqual(2, shortcut_rejection.returncode, shortcut_rejection.stderr)
        self.assertIn('ROOT OPERATION PROFILE', shortcut_rejection.stderr)
        self.assertIn('anonymous scope', shortcut_rejection.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.directory = pathlib.Path(temporary.name)
        self.engine = self.directory / "engine.sh"

        self.engine.write_text(r'''set -eu
printf '%s\n' "$1" >> "$PROBE_CALLS"
identifier=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$1" in
    image)
        printf 'PRIVATE_INSPECT_CAUSE\n' >&2
        exit 31
        ;;
    create)
        shift
        # Retain the engine's created label for the owner's removal admission.
        while [[ $1 != --cidfile ]]; do
            if [[ $1 == --label ]]; then printf '%s\n' "${2#*=}" > "$PROBE_STATE.owner"; fi
            shift
        done
        printf '%s' "$identifier" > "$2"
        touch "$PROBE_STATE"
        if [[ $PROBE_SCENARIO == uncertain-create ]]; then
            printf 'b%.0s' {1..64}; printf '\n'; exit 7
        fi
        printf '%s\n' "$identifier"
        ;;
    start)
        if [[ $PROBE_SCENARIO == primary-failure ]]; then exit 23; fi
        if [[ $PROBE_SCENARIO == attachment-timeout ]]; then sleep 5; fi
        ;;
    ps)
        if [[ $PROBE_SCENARIO == uncertain-create ]]; then exit 0; fi
        if [[ $PROBE_SCENARIO == enumeration-failure ]]; then exit 19; fi
        if [[ $PROBE_SCENARIO == malformed-list ]]; then printf '%s\0\n' "$identifier"; exit; fi
        if [[ -e $PROBE_STATE ]]; then printf '%s\n' "$identifier"; fi
        ;;
    inspect)
        [[ $2 == --format && $3 == *org.nmr-provider-tools.operation* ]]
        cat "$PROBE_STATE.owner"
        ;;
    rm)
        touch "$PROBE_CLEANUP_READY"
        if [[ $PROBE_SCENARIO == repeated-signals ]]; then sleep 1; fi
        case "$PROBE_SCENARIO" in
            residue|primary-failure) exit 0 ;;
            *) rm -- "$PROBE_STATE" ;;
        esac
        ;;
    *) exit 99 ;;
esac
''')

        self.environment = os.environ | {
            "PROBE_CALLS": str(self.directory / "calls"),
            "PROBE_STATE": str(self.directory / "state"),
            "PROBE_REPORT": str(self.directory / "report"),
            "PROBE_CLEANUP_READY": str(self.directory / "ready"),
            "PROBE_ENGINE": str(self.engine),
            "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///var/run/docker.sock",
            "DOCKER_CONTEXT_INPUT_ORIGIN": "command line",
            "DOCKER_CONTEXT_INPUT": "default",
        }

    def invocation(self, scenario):
        script = '''set -euo pipefail
root=$1
source "$root/host/tools/container_operation.sh"
operation_begin "$root"
printf '%s\\n' "$operation_directory" "$docker_client_directory" > "$PROBE_REPORT"
engine=(bash "$PROBE_ENGINE")
if [[ $PROBE_SCENARIO == unknown-retirement ]]; then
    inference_retirement_confirmed=false
    operation_call 'forbidden dispatch' 1 stdio true
fi
if [[ $PROBE_SCENARIO == settled-stream-failure ]]; then
    printf 'captured build input\\n' > "$operation_directory/source"
    operation_call 'settled failed stream build stage' 2 stdio bash -o pipefail -c '
        cat "$1" | { cat > "$2"; exit 23; }
    ' bash "$operation_directory/source" "$PROBE_REPORT.stream"
fi
budget=10
if [[ $PROBE_SCENARIO == attachment-timeout ]]; then budget=1; fi
if operation_run "$budget" inert-image; then exit 0; else exit "$?"; fi
'''

        return (["bash", "-c", script, "bash", str(ROOT)], self.environment | {"PROBE_SCENARIO": scenario})

    def test_checker_inspection_failure_retains_private_cause_before_worker_creation(self) -> None:
        selector = self.directory / "selector/hub"

        selector.mkdir(parents=True)

        (selector / "image_build.py").write_text("""
import os
print(os.environ["PROBE_CHECKER_IMAGE"])
""")

        image_reference = "sha256:" + "b" * 64
        retained_logs = self.directory / "logs"

        retained_logs.mkdir()

        script = r"""
set -euo pipefail
source "$1/host/tools/container_operation.sh"
operation_begin "$2"
printf '%s\n' "$operation_directory" "$docker_client_directory" > "$PROBE_REPORT"
engine=(bash "$PROBE_ENGINE")
root=$2
operation_log_root=$2/logs
HUB_RELEASE_ROOT=$2/selector
source "$1/operations/checker/image_identity.sh"
checker_admit_tools
operation_run 1 inert-image
"""

        result = subprocess.run(
            ["bash", "-c", script, "bash", str(ROOT), str(self.directory)],
            env=self.environment
            | {"PROBE_CHECKER_IMAGE": image_reference, "PROBE_SCENARIO": "checker-inspect-failure"},
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

        self.assertEqual(31, result.returncode, msg=result.stderr)
        self.assertIn(image_reference, result.stderr)
        self.assertIn(self.environment["NMR_SELECTED_DOCKER_ENDPOINT"], result.stderr)
        self.assertIn("make build PROFILE=checker", result.stderr)
        self.assertIn("logs/checker-image.stderr", result.stderr)
        self.assertNotIn("PRIVATE_INSPECT_CAUSE", result.stderr)
        self.assertEqual("PRIVATE_INSPECT_CAUSE\n", (retained_logs / "checker-image.stderr").read_text())
        self.assertNotIn("create", (self.directory / "calls").read_text().splitlines())

        for private_path in self.owned_paths():
            self.assertFalse(private_path.exists())

    def owned_paths(self):
        operation_directories = [pathlib.Path(line) for line in (self.directory / "report").read_text().splitlines()]

        for operation_directory in operation_directories:
            self.assertEqual(pathlib.Path("/tmp"), operation_directory.parent)
            self.addCleanup(shutil.rmtree, operation_directory, ignore_errors=True)

        return operation_directories

    def run_probe(self, scenario):
        (command, environment) = self.invocation(scenario)

        return subprocess.run(command, env=environment, capture_output=True, text=True, timeout=15, check=False)

    def identity_invocation(self, scenario):
        shadow = self.directory / "identity-checkout"

        for owner in ('tools', 'hub'):
            shutil.copytree(ROOT / 'host' / owner, shadow / 'host' / owner)

        acquisition = shadow / "bootstrap/acquisition/acquisition_tool"

        acquisition.mkdir(parents=True)

        # The published owner is an external port here. Its own tests qualify
        # probing; this fixture exposes its call, result, and retirement receipt.
        (acquisition / "owner.sh").write_text(
            '''printf 'source\\n' >> "$PROBE_IDENTITY_EVENTS"
acquisition_project_ids() {
    printf 'project\\n' >> "$PROBE_IDENTITY_EVENTS"
    printf '%s\\n' "${@:2:3}" "${@:6}" > "$PROBE_IDENTITY_ARGUMENTS"
    case "$PROBE_SCENARIO" in
        missing-receipt) return 0 ;;
        malformed-receipt) printf 'retired\\nextra\\n' > "$5"; return 0 ;;
    esac
    printf 'retired\\n' > "$5"
    case "$PROBE_SCENARIO" in
        identity-failure) return 23 ;;
        identity-signal) return 143 ;;
    esac
    local -n fixture_output=$1
    fixture_output=(17 29)
}
'''
        )

        script = '''set -euo pipefail
root=$1
python3() {
    printf 'verify\\n' >> "$PROBE_IDENTITY_EVENTS"
    if [[ $PROBE_SCENARIO == verification-failure ]]; then return 31; fi
}
source "$root/host/tools/container_operation.sh"
operation_begin "$root"
printf '%s\\n' "$operation_directory" "$docker_client_directory" > "$PROBE_REPORT"
engine=(bash "$PROBE_ENGINE")
operation_host_uid=old-uid
operation_host_gid=old-gid
if operation_host_identity "$root/bootstrap/acquisition" pinned-image /probe/python 1001 1002; then status=0; else status=$?; fi
printf '%s\\n' "$status" "$operation_host_uid" "$operation_host_gid" "$inference_retirement_confirmed" > "$PROBE_IDENTITY_RESULT"
if [[ $PROBE_SCENARIO == identity-success ]]; then
    operation_call 'settled identity follow-up' 1 stdio bash -c 'printf "native\\n" >> "$PROBE_IDENTITY_EVENTS"'
fi
if [[ $PROBE_SCENARIO == missing-receipt || $PROBE_SCENARIO == malformed-receipt ]]; then
    if operation_call 'forbidden native dispatch' 1 stdio bash -c 'printf "native\\n" >> "$PROBE_IDENTITY_EVENTS"'; then next_native=0; else next_native=$?; fi
    if operation_host_identity "$root/bootstrap/acquisition" next-image /probe/python 1001 1002; then next_identity=0; else next_identity=$?; fi
    printf '%s\\n' "$next_native" "$next_identity" "$inference_retirement_confirmed" >> "$PROBE_IDENTITY_RESULT"
fi
exit "$status"
'''

        environment = self.environment | {
            "PROBE_SCENARIO": scenario,
            "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///fixture-selected.sock",
            "PROBE_IDENTITY_EVENTS": str(self.directory / "identity-events"),
            "PROBE_IDENTITY_ARGUMENTS": str(self.directory / "identity-arguments"),
            "PROBE_IDENTITY_RESULT": str(self.directory / "identity-result"),
        }

        return (["bash", "-c", script, "bash", str(shadow)], environment)

    def run_identity_probe(self, scenario):
        (command, environment) = self.identity_invocation(scenario)

        return subprocess.run(command, env=environment, capture_output=True, text=True, timeout=15, check=False)

    def test_shared_identity_owner_receives_selected_endpoint_policy_and_map_order(self):
        probe_process = self.run_identity_probe("identity-success")

        self.assertEqual(0, probe_process.returncode, msg=probe_process.stderr)

        self.assertEqual(
            ["verify", "source", "project", "native"],
            (self.directory / "identity-events").read_text().splitlines()
        )

        self.assertEqual(
            [
                "2",
                "unix:///fixture-selected.sock",
                "pinned-image",
                "--interpreter",
                "/probe/python",
                "--user-uid",
                "0",
                "--user-gid",
                "0",
                "--memory-bytes",
                "67108864",
                "--pids-limit",
                "16",
                "--nano-cpus",
                "1000000000",
                "--map",
                "uid",
                "inverse",
                "1001",
                "--map",
                "gid",
                "inverse",
                "1002",
            ],
            (self.directory / "identity-arguments").read_text().splitlines(),
        )

        self.assertEqual(["0", "17", "29", "true"], (self.directory / "identity-result").read_text().splitlines())
        self.assertFalse((self.directory / "calls").exists())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def assert_identity_receipt_blocks_dispatch(self, scenario):
        probe_process = self.run_identity_probe(scenario)

        self.assertEqual(2, probe_process.returncode, msg=probe_process.stderr)
        self.assertEqual(["verify", "source", "project"], (self.directory / "identity-events").read_text().splitlines())

        self.assertEqual(
            ["2", "old-uid", "old-gid", "true", "2", "2", "true"],
            (self.directory / "identity-result").read_text().splitlines(),
        )

        self.assertTrue(all(owned_path.is_dir() for owned_path in self.owned_paths()))
        self.assertFalse((self.directory / "calls").exists())
        self.assertIn("Cannot dispatch after an unresolved operation effect", probe_process.stderr)

    def test_missing_identity_receipt_blocks_dispatch_and_retains_inputs(self):
        self.assert_identity_receipt_blocks_dispatch("missing-receipt")

    def test_malformed_identity_receipt_blocks_dispatch_and_retains_inputs(self):
        self.assert_identity_receipt_blocks_dispatch("malformed-receipt")

    def assert_settled_identity_failure(self, scenario, status):
        probe_process = self.run_identity_probe(scenario)

        self.assertEqual(status, probe_process.returncode, msg=probe_process.stderr)

        self.assertEqual(
            [str(status), "old-uid", "old-gid", "true"],
            (self.directory / "identity-result").read_text().splitlines(),
        )

        self.assertFalse((self.directory / "calls").exists())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_settled_identity_failure_preserves_status_and_prior_ids(self):
        self.assert_settled_identity_failure("identity-failure", 23)

    def test_settled_identity_signal_preserves_status_and_prior_ids(self):
        self.assert_settled_identity_failure("identity-signal", 143)

    def test_identity_verification_failure_stops_before_sourcing_or_probe(self):
        probe_process = self.run_identity_probe("verification-failure")

        self.assertEqual(31, probe_process.returncode, msg=probe_process.stderr)
        self.assertEqual(["verify"], (self.directory / "identity-events").read_text().splitlines())

        self.assertEqual(
            ["31", "old-uid", "old-gid", "true"],
            (self.directory / "identity-result").read_text().splitlines()
        )

        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_success_removes_owned_containers_before_temporary_inputs(self) -> None:
        probe_process = self.run_probe("success")

        self.assertEqual(0, probe_process.returncode, msg=probe_process.stderr)

        self.assertEqual(
            ["create", "start", "ps", "inspect", "rm", "ps", "ps"],
            (self.directory / "calls").read_text().splitlines()
        )

        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_failed_client_preparation_keeps_private_cause_without_false_engine_unknown(self) -> None:
        consumer_root = self.directory / "consumer"

        consumer_root.mkdir()
        allocation_inventory = self.directory / "allocations"

        preparation_script = r'''set -euo pipefail
root=$1 project=$2
mktemp() {
    local allocated
    allocated=$(command mktemp "$@") || return "$?"
    printf '%s\n' "$allocated" >> "$PROBE_ALLOCATIONS"
    printf '%s\n' "$allocated"
}
mkdir() { printf 'private client setup refused\n' >&2; return 23; }
source "$root/host/tools/container_operation.sh"
if operation_begin "$project"; then exit 99; fi
engine=(bash "$PROBE_ENGINE")
if operation_call 'forbidden dispatch after setup failure' 1 stdio true; then exit 98; fi
exit 23
'''

        preparation_process = subprocess.run(
            ["bash", "-c", preparation_script, "bash", str(ROOT), str(consumer_root)],
            env=self.environment | {"PROBE_ALLOCATIONS": str(allocation_inventory)},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        allocated_paths = [pathlib.Path(path) for path in allocation_inventory.read_text().splitlines()]

        for allocated_path in allocated_paths:
            self.assertEqual(pathlib.Path("/tmp"), allocated_path.parent)
            self.addCleanup(shutil.rmtree, allocated_path, ignore_errors=True)

        (operation_scratch,) = [path for path in allocated_paths if path.name.startswith("nmr-provider-tools.")]
        (private_client_cause,) = [path for path in allocated_paths if path.name.startswith("nmrnet-docker-client.")]

        self.assertEqual(23, preparation_process.returncode, msg=preparation_process.stderr)
        self.assertFalse(operation_scratch.exists())
        self.assertEqual("private client setup refused\n", (private_client_cause / "preparation.log").read_text())
        self.assertFalse((self.directory / "calls").exists())
        self.assertNotIn("Container cleanup could not", preparation_process.stderr)
        self.assertIn(str(private_client_cause), preparation_process.stderr)
        self.assertTrue(all(not path.exists() for path in allocated_paths if path != private_client_cause))

        with directory_lease(consumer_root, exclusive=True):
            pass

    def test_false_success_removal_and_failed_enumeration_retain_inputs(self) -> None:
        for scenario in ("residue", "enumeration-failure", "malformed-list"):
            with self.subTest(scenario=scenario):
                probe_process = self.run_probe(scenario)
                retained_directories = self.owned_paths()

                self.assertEqual(2, probe_process.returncode, msg=probe_process.stderr)
                self.assertTrue(all(owned_path.is_dir() for owned_path in retained_directories))
                self.assertIn(str(retained_directories[0]), probe_process.stderr)

    def test_primary_failure_survives_cleanup_failure(self):
        probe_process = self.run_probe("primary-failure")

        self.assertEqual(23, probe_process.returncode, msg=probe_process.stderr)
        self.assertTrue(all(owned_path.is_dir() for owned_path in self.owned_paths()))

    def test_failed_create_is_never_started_and_retains_even_after_empty_listing(self):
        probe_process = self.run_probe("uncertain-create")

        self.assertEqual(7, probe_process.returncode, msg=probe_process.stderr)
        self.assertNotIn("start", (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(owned_path.is_dir() for owned_path in self.owned_paths()))

    def test_unknown_local_retirement_forbids_next_dispatch_and_cleanup(self):
        probe_process = self.run_probe("unknown-retirement")

        self.assertEqual(2, probe_process.returncode, msg=probe_process.stderr)
        self.assertFalse((self.directory / "calls").exists())
        self.assertTrue(all(owned_path.is_dir() for owned_path in self.owned_paths()))

    def test_settled_failed_stream_releases_temporary_inputs(self):
        probe_process = self.run_probe("settled-stream-failure")

        self.assertEqual(23, probe_process.returncode, msg=probe_process.stderr)

        self.assertEqual(
            "captured build input\n",
            pathlib.Path(self.environment["PROBE_REPORT"] + ".stream").read_text()
        )

        self.assertFalse((self.directory / "calls").exists())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_attachment_deadline_retires_client_and_container_before_releasing_inputs(self):
        probe_process = self.run_probe("attachment-timeout")

        self.assertEqual(124, probe_process.returncode, msg=probe_process.stderr)
        self.assertIn("rm", (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_repeated_signals_do_not_interrupt_teardown(self):
        (command, environment) = self.invocation("repeated-signals")

        with subprocess.Popen(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        ) as child_process:
            deadline = time.monotonic() + 10

            while (not (self.directory / "ready").exists()) and (time.monotonic() < deadline):
                time.sleep(0.01)

            self.assertTrue((self.directory / "ready").exists())
            child_process.send_signal(signal.SIGTERM)
            child_process.send_signal(signal.SIGHUP)
            (_, diagnostic) = child_process.communicate(timeout=10)

        self.assertEqual(0, child_process.returncode, msg=diagnostic)
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def transaction_fixture(self):
        project = self.directory / "transaction-project"
        pool = self.directory / "transaction-pool"
        bundle = self.directory / "installed-host"

        project.mkdir()
        pool.mkdir()
        hub_environment = issued_hub(self, project)

        # Inject faults into a private copy. Capture still verifies the
        # untouched issued release against the checkout pin.
        shutil.copytree(
            hub_environment['HUB_RELEASE_ROOT'],
            bundle,
            ignore=shutil.ignore_patterns('acquisition-manifest.json')
        )

        # This engine models build publication. Automatic retirement has its
        # own transaction tests and must not infer absence from this inventory.
        (bundle / 'tools/image_retirement.sh').write_text('#!/usr/bin/env bash\n'
            'exit 0\n')

        acquisition = bundle / "acquisition_tool"

        with (acquisition / "context.py").open("a") as adapter:
            adapter.write(r"""
def _git_command(root, *arguments, **_):
    return ([
        sys.executable, os.environ['PROOF_ENGINE'], '--git',
        '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
        '-C', str(root), *arguments,
    ], os.environ)
""")

        base = "sha256:" + "c" * 64

        project_text = (
            '[project]\n'
            'dependencies=[]\n'
        )

        lock_text = json.dumps(
            {
                "inputs": {"pyproject.toml": hashlib.sha256(project_text.encode()).hexdigest()},
                "requested-groups": [],
            }
        )

        committed_sources = {
            "hub/release.json": (project / "hub/release.json").read_text(),
            "compose/images.yaml": f"""x-build-targets: &build-targets
  provider:
    build: {{context: ., dockerfile: Dockerfile}}
    x-package:
      project: ../pyproject.toml
      lock: ../pylock.toml
      base: {base}
services: *build-targets
""",
            "Dockerfile": "FROM environment\n"
                "COPY payload.py /payload.py\n",
            "payload.py": 'VALUE = "committed"\n',
            "pyproject.toml": project_text,
            "pylock.toml": lock_text,
        }

        for (name, contents) in committed_sources.items():
            source = project / name

            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(contents)

        (pool / "wheelhouse.pyz").write_bytes(b"selected tool fixture")
        (pool / "fixture.whl").write_bytes(b"selected wheel bytes")
        (pool / "unselected.whl").write_bytes(b"not in the verified selection")
        (project / "builds").mkdir()

        (project / "builds/wheelhouse-release.json").write_text(
            json.dumps(
                {
                    "name": "wheelhouse.pyz",
                    "sha256": hashlib.sha256((pool / "wheelhouse.pyz").read_bytes()).hexdigest(),
                }
            )
        )

        # Identity projection is an already qualified external port. The real
        # source verifier still admits the complete captured fixture inventory.
        operation_source = (bundle / 'tools/container_operation.sh').read_text()

        self.assertEqual(1, operation_source.count('operation_host_identity() {'))

        (bundle / 'tools/container_operation.sh').write_text(
            operation_source.replace('operation_host_identity() {', 'fixture_host_identity() {', 1)
            + r'''operation_host_identity() {
    [[ $1 == "$operation_record_run/inputs/hub" && $2 == sha256:$(printf 'c%.0s' {1..64}) ]]
    [[ $3 == /usr/local/bin/python && $4 == "$(id -u)" && $5 == "$(id -g)" ]]
    operation_host_uid=$4 operation_host_gid=$5
}
'''
        )

        publication = r'''
_fixture_publish_images = publish_images
def publish_images(*arguments, **keywords):
    import time
    if os.environ.get('PROOF_INTERRUPT_PUBLICATION'):
        raise InterruptedError('interrupted after image admission')
    if os.environ.get('PROOF_GATE_PUBLISH'):
        evidence = Path(os.environ['PROOF_DIR'])
        (evidence / 'publish.ready').touch()
        while not (evidence / 'publish.release').exists():
            time.sleep(.01)
    return _fixture_publish_images(*arguments, **keywords)
'''

        work_path = bundle / 'hub/work.py'
        work_source = work_path.read_text()

        entrypoint = (
            "\n"
            "if __name__ == '__main__':\n"
        )

        self.assertEqual(1, work_source.count(entrypoint))
        work_path.write_text(work_source.replace(entrypoint, publication + entrypoint))

        self.engine.write_text(r'''import hashlib, json, os, pathlib, sys, time
if sys.argv[1:2] == ['--git']:
    arguments = sys.argv[2:]
    expected = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-C', os.environ['PROOF_PROJECT']]
    if arguments[:6] != expected:
        raise SystemExit('Unexpected source Git command prefix')
    arguments = arguments[6:]
    source_revision = os.environ.get('PROOF_SOURCE_REVISION', 'a' * 40)
    sources = {name: contents.encode() for name, contents in json.loads(os.environ['PROOF_COMMITTED_SOURCE']).items()}
    blobs = {hashlib.sha1(b'blob ' + str(len(contents)).encode() + b'\0' + contents).hexdigest(): (name, contents) for name, contents in sources.items()}
    if arguments[0] == 'show':
        revision, name = arguments[1].split(':', 1)
        if revision != source_revision: raise SystemExit('Unexpected dependency revision')
        sys.stdout.buffer.write(sources[name])
    elif arguments == ['cat-file', '--batch']:
        fault = os.environ.get('PROOF_GIT_FAULT')
        for index, requested in enumerate(sys.stdin):
            object_id = requested.strip()
            payload = blobs[object_id][1]
            if index == 1 and fault == 'wrong-object':
                object_id = '0' * 40
            header = f'{object_id} blob {len(payload)}\n'.encode()
            if index == 1 and fault == 'truncated':
                sys.stdout.buffer.write(header + payload[:-1])
                sys.exit(0)
            sys.stdout.buffer.write(header + payload + b'\n')
            sys.stdout.flush()
        if fault == 'extra':
            sys.stdout.buffer.write(b'unrequested')
        if fault == 'late-exit':
            sys.exit(73)
    elif arguments[0] == 'ls-tree':
        recursive, terminated = '-r' in arguments, '-z' in arguments
        position = arguments.index('--')
        if arguments[position - 1] != source_revision:
            raise SystemExit('Unexpected source revision')
        selectors = arguments[position + 1:] or ['.']
        entries = {}
        for object_id, (name, contents) in blobs.items():
            for selector in selectors:
                if selector != '.' and selector != name and not name.startswith(selector + '/'):
                    continue
                selected_name = name
                if not recursive:
                    if selector == '.':
                        selected_name = name.split('/', 1)[0]
                    elif selector != name:
                        selected_name = selector
                if selected_name == name:
                    entries[selected_name] = ('100644 blob', object_id)
                else:
                    entries[selected_name] = ('040000 tree', 'd' * 40)
        separator = b'\0' if terminated else b'\n'
        for name, (entry_kind, object_id) in sorted(entries.items()):
            sys.stdout.buffer.write(entry_kind.encode() + b' ' + object_id.encode() + b'\t' + name.encode() + separator)
    else:
        raise SystemExit('Unexpected source Git operation')
    raise SystemExit(0)
p=pathlib.Path(os.environ['PROOF_DIR']); state=p/'containers';state.mkdir(exist_ok=True)
a=sys.argv[1:]
with (p/'private-paths').open('a') as output: output.write(os.environ['PROOF_CLIENT_DIR']+'\n')
# Metadata commands inherit a per-file write limit. Keep each observed call in
# its own bounded record instead of growing a shared fixture log past that limit.
calls=p/'calls';calls.mkdir(exist_ok=True)
(calls/f'{len(list(calls.iterdir())):04d}.json').write_text(json.dumps(a))
if a[0]=='compose':
    targets={'provider':{'build':{'context':'.','dockerfile':'Dockerfile'},
        'x-package':{'project':'../pyproject.toml','lock':'../pylock.toml','base':'sha256:'+'c'*64}}}
    # Compose retains generic root extensions but drops typed service extensions.
    declaration={'x-build-targets':targets, 'services':{
        role:{key:value for key,value in target.items() if not key.startswith('x-')}
        for role,target in targets.items()}}
    print(json.dumps(declaration))
elif a[0]=='create':
    label=next(value for value in a if value.startswith('org.nmr-provider-tools.operation='))
    with (p/'private-paths').open('a') as output: output.write('/tmp/'+label.split('=',1)[1]+'\n')
    n=len(list(state.iterdir()))+1;identity=f'{n:064x}'
    pathlib.Path(a[a.index('--cidfile')+1]).write_text(identity)
    (state/identity).write_text(json.dumps(a))
    print(identity)
elif a[0]=='start':
    if os.environ.get('PROOF_HOLD_START'):
        (p/'start.ready').touch()
        while not (p/'start.release').exists(): time.sleep(.01)
    args=json.loads((state/a[-1]).read_text())
    stage=next(x.split('src=',1)[1].split(',dst=',1)[0] for x in args if ',dst=/stage,' in x)
    stage=pathlib.Path(stage)
    wheel=pathlib.Path(os.environ['PROOF_POOL'])/'fixture.whl'
    result={'artifact_entries':[{'filename':wheel.name,'source_path':'/pool/'+wheel.name,'sha256':hashlib.sha256(wheel.read_bytes()).hexdigest()}]}
    if '--requirements' in args:
        output=pathlib.Path(args[args.index('--requirements')+1]).relative_to('/scratch')
        artifact=result['artifact_entries'][0]
        (stage/'scratch'/output).write_text('file://'+artifact['source_path']+' --hash=sha256:'+artifact['sha256']+'\n')
    if os.environ.get('PROOF_OMIT_SELECTION'): result['artifact_entries'].clear()
    if os.environ.get('PROOF_REPLACE_WHEEL'): wheel.write_bytes(b'changed after verification')
    print(json.dumps(result))
elif a[0]=='inspect':
    if 'org.nmr-provider-tools.operation' in a[a.index('--format')+1]:
        args=json.loads((state/a[-1]).read_text())
        print(next(value.split('=',1)[1] for value in args if value.startswith('org.nmr-provider-tools.operation=')))
    else:
        print('false 0')
elif a[0]=='logs':
    args=json.loads((state/a[-1]).read_text())
    wheel=pathlib.Path(os.environ['PROOF_POOL'])/'fixture.whl'
    print(json.dumps({'artifact_entries':[{'filename':wheel.name,'source_path':'/pool/'+wheel.name,'sha256':hashlib.sha256(wheel.read_bytes()).hexdigest()}]}))
elif a[:2]==['buildx','bake']:
    if '--print' in a:
        target={'args':{'PYTHON_BASE':'sha256:'+'c'*64},'tags':['fixture:original'],'context':'.','dockerfile':'Dockerfile'}
        if os.environ.get('PROOF_MISSING_CONTEXT'):
            target['contexts']={'first':'docker-image://sha256:'+'c'*64,'second':'docker-image://sha256:'+'d'*64}
        print(json.dumps({'target':{a[-1]:target}}))
    else:
        native=pathlib.Path(os.environ['BUILDX_CONFIG'])/'refs'
        group='sgesyv32l92ikfkhjnq4f7n4l'
        refs=['720wodzsp8a2k7umklomtwj52','9j2yk387ivfk5ziaj07brfrqp']
        plan=json.loads(pathlib.Path(a[a.index('-f')+1]).read_text())['target']
        (native/'__group__').mkdir(parents=True,exist_ok=True)
        (native/'default/default').mkdir(parents=True,exist_ok=True)
        group_state={'Targets':['provider'],'Refs':refs}
        group_state.update(json.loads(os.environ.get('PROOF_BUILD_GROUP','{}')))
        (native/'__group__'/group).write_text(json.dumps(group_state))
        for uid,(target,definition) in zip(refs,plan.items(),strict=True):
            local=pathlib.Path(definition['context']).resolve()
            dockerfile=(local/definition['dockerfile']).resolve()
            (native/'default/default'/uid).write_text(json.dumps({
                'Target':target,'LocalPath':str(local),'DockerfilePath':str(dockerfile),'GroupRef':group}))
        (p/'bake.ready').touch()
        while not (p/'bake.release').exists(): time.sleep(.01)
        status=int(os.environ.get('PROOF_BAKE_STATUS','0'))
        if not status: pathlib.Path(a[a.index('--metadata-file')+1]).write_text(json.dumps({'provider':{'containerimage.digest':os.environ.get('PROOF_IDENTITY','sha256:'+'a'*64)}}))
        if status: print('original Bake solve failure',file=sys.stderr)
        sys.exit(status)
elif a[:2]==['buildx','inspect']:
    print('Name: default\nDriver: '+os.environ.get('PROOF_BUILD_DRIVER','docker')+'\n\nNodes:\nName: default')
elif a[:3]==['buildx','history','inspect']:
    uid=a[a.index('--builder')+2]
    history=json.loads(os.environ.get('PROOF_BUILD_HISTORY','{}'))
    if uid not in history: sys.exit(1)
    print(json.dumps(history[uid]))
    sys.exit(int(os.environ.get('PROOF_HISTORY_STATUS','0')))
elif a[0]=='info': print('["name=rootless"]')
elif a[:2]==['image','inspect']:
    aliases=json.loads((p/'image-aliases').read_text()) if (p/'image-aliases').exists() else {}
    if a[a.index('--format')+1]=='{{json .RepoDigests}}': print(os.environ.get('PROOF_NATIVE_DIGESTS','[]'))
    elif a[-1] in aliases: print(aliases[a[-1]])
    elif a[-1]=='sha256:'+'d'*64 and os.environ.get('PROOF_MISSING_CONTEXT'): sys.exit(1)
    elif a[-1]=='sha256:'+'c'*64 and a[a.index('--format')+1]=='{{.Id}}':
        if cause:=os.environ.get('PROOF_INSPECT_FAILURE'):
            print(cause,file=sys.stderr)
            sys.exit(1)
        print(os.environ.get('PROOF_INPUT_ID',a[-1]))
    elif a[-1]=='sha256:'+'c'*64:
        if os.environ.get('PROOF_BASE_FAILURE'): sys.exit(1)
        print(json.dumps({'id':a[-1],'os':'linux','architecture':'amd64'}))
    else: print(os.environ.get('PROOF_OBSERVED_ID','sha256:'+'b'*64))
elif a[:2]==['image','ls']:
    aliases=json.loads((p/'image-aliases').read_text()) if (p/'image-aliases').exists() else {}
    if '--digests' in a:
        for entry in json.loads(os.environ.get('PROOF_PREEXISTING_DIGESTS','[]')): print(json.dumps(entry))
    elif a[-1] in aliases: print(aliases[a[-1]])
elif a[:2]==['image','tag']:
    if os.environ.get('PROOF_INSPECT_FAILURE'): sys.exit(1)
    aliases=json.loads((p/'image-aliases').read_text()) if (p/'image-aliases').exists() else {}
    aliases[a[-1]]=a[-2]
    (p/'image-aliases').write_text(json.dumps(aliases))
    if os.environ.get('PROOF_TAG_FAILURE'): sys.exit(1)
elif a[:2]==['image','rm']:
    aliases=json.loads((p/'image-aliases').read_text()); del aliases[a[-1]]
    (p/'image-aliases').write_text(json.dumps(aliases))
elif a[0]=='ps':
    selected_id=next((argument.removeprefix('id=') for argument in a if argument.startswith('id=')),None)
    for f in state.iterdir():
        if selected_id is None or f.name==selected_id: print(f.name)
elif a[:2]==['container','inspect']:
    for identity in a[4:]:
        grants=json.loads((state/identity).read_text())
        mounts=[{'Source':grant.split('src=',1)[1].split(',',1)[0]} for grant in grants if grant.startswith('type=bind,src=')]
        print(json.dumps({'Id':identity,'Labels':{},'Mounts':mounts}))
elif a[0]=='rm':
    if os.environ.get('PROOF_HOLD_RM'):
        (p/'rm.ready').touch()
        while not (p/'rm.release').exists(): time.sleep(.01)
    for x in a[1:]:
        if not x.startswith('-'): (state/x).unlink()
else: raise SystemExit('unsupported fake engine call '+repr(a))
''')

        environment = (
            self.environment
            | hub_environment
            | fixture_docker(self.engine)
            | {
                "PROOF_POOL": str(pool),
                "PROOF_PROJECT": str(project),
                "PROOF_COMMITTED_SOURCE": json.dumps(committed_sources),
            }
        )

        command = [
            "bash",
            "-c",
            r'''set -euo pipefail
project=$1
bundle=$2
git() {
    [[ $# == 5 && $1 == -C && $2 == "$PROOF_PROJECT" && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    [[ ! -v GIT_DIR ]]
    printf 'a%.0s' {1..40}; printf '\n'
}
export -f git
exec bash "$bundle/tools/image_build.sh" "$project" unix:///fixture.sock provider "$3"
''',
            "bash",
            str(project),
            str(bundle),
            str(pool),
        ]

        return (project, pool, environment, command)

    def context_capture_fixture(self):
        (project, _pool, environment, _command) = self.transaction_fixture()
        committed_sources = json.loads(environment["PROOF_COMMITTED_SOURCE"])

        for source_name in ("model/binding.py", "upstream/model.py"):
            source_file = project / source_name

            source_file.parent.mkdir(parents=True, exist_ok=True)
            source_file.write_text("MODEL = " + repr(source_name) + "\n")
            committed_sources[source_name] = source_file.read_text()

        environment["PROOF_COMMITTED_SOURCE"] = json.dumps(committed_sources)
        self.git_checkouts = {project: environment}

        git_command = context._git_command

        def fixture_git(
            repository_root: pathlib.Path,
            *git_arguments: str,
            **git_options: bool,
        ) -> tuple[list[str], dict[str, str]]:
            (command, _) = git_command(repository_root, *git_arguments, **git_options)

            return ([sys.executable, str(self.engine), '--git', *command[1:]], self.git_checkouts[repository_root])

        self.enterContext(patch.object(context, '_git_command', fixture_git))
        release_root = pathlib.Path(environment["HUB_RELEASE_ROOT"])

        bake_target = {
            "context": "containers/worker",
            "dockerfile": str(release_root / "images/python.Dockerfile"),
            "target": "runner",
            "contexts": {"model": "model", "upstream": "upstream"},
        }

        return (project, release_root, bake_target)

    def test_shared_runner_captures_empty_primary_without_borrowing_named_source(self):
        (project, release_root, bake_target) = self.context_capture_fixture()

        for primary_context in ("containers/worker", "model"):
            with self.subTest(primary_context=primary_context):
                capture_directory = self.directory / primary_context.replace("/", "-")

                (captured_target, inventory) = image_build.capture_target(
                    repository_root=project,
                    source_revision="a" * 40,
                    bake_target=bake_target | {"context": primary_context},
                    capture_directory=capture_directory,
                    release_root=release_root,
                    hub_inputs=release_root,
                )

                self.assertEqual(capture_directory / "empty", pathlib.Path(captured_target["context"]))
                self.assertEqual([], list(pathlib.Path(captured_target["context"]).iterdir()))
                self.assertEqual({"model/binding.py", "upstream/model.py"}, {member["path"] for member in inventory})

                for (context_name, source_name) in (("model", "binding.py"), ("upstream", "model.py")):
                    captured_file = pathlib.Path(captured_target["contexts"][context_name]) / source_name

                    self.assertEqual((project / context_name / source_name).read_bytes(), captured_file.read_bytes())

    def test_empty_runner_primary_does_not_excuse_required_contexts_or_domain_sources(self):
        (project, release_root, bake_target) = self.context_capture_fixture()

        rejected_targets = [
            (bake_target | {"contexts": bake_target["contexts"] | {context_name: "missing-" + context_name}})
            for context_name in ("model", "upstream")
        ]

        rejected_targets.extend(
            (
                bake_target | {"target": "provider"},
                bake_target | {"dockerfile": "Dockerfile"},
            )
        )

        for (target_index, rejected_target) in enumerate(rejected_targets):
            with (
                self.subTest(bake_target=rejected_target),
                self.assertRaisesRegex(ValueError, "Source selector matches no blobs"),
            ):
                image_build.capture_target(
                    repository_root=project,
                    source_revision="a" * 40,
                    bake_target=rejected_target,
                    capture_directory=self.directory / ("rejected-" + str(target_index)),
                    release_root=release_root,
                    hub_inputs=release_root,
                )

    def test_late_git_failures_never_publish_the_first_file(self) -> None:
        """One valid response cannot authorize a partial capture, even if Git exits zero."""
        (project, _, _) = self.context_capture_fixture()
        destination = self.directory / 'capture'

        def capture() -> None:
            context.materialize_git(
                repository_root=project,
                source_revision='a' * 40,
                source_selectors=['model/binding.py', 'upstream/model.py'],
                capture_directory=destination,
            )

        for (fault, diagnostic) in (('wrong-object', 'upstream/model.py'), ('truncated', 'upstream/model.py'), ('extra', 'Unexpected data')):
            with self.subTest(fault=fault):
                self.git_checkouts[project]['PROOF_GIT_FAULT'] = fault

                with self.assertRaisesRegex(ValueError, diagnostic):
                    capture()

                self.assertFalse(destination.exists())

        self.git_checkouts[project]['PROOF_GIT_FAULT'] = 'late-exit'

        with self.assertRaises(subprocess.CalledProcessError) as failure:
            capture()

        self.assertEqual(73, failure.exception.returncode)
        self.assertFalse(destination.exists())
        del self.git_checkouts[project]['PROOF_GIT_FAULT']
        (project / 'upstream/model.py').write_bytes(b'changed')

        with self.assertRaisesRegex(ValueError, 'Selected source differs from commit: upstream/model.py'):
            capture()

        self.assertFalse(destination.exists())

    def test_parent_gitlink_exports_pinned_bytes_without_changing_child_checkout(self):
        (project, release_root, target) = self.context_capture_fixture()
        child = project / 'vendor/upstream'
        child.parent.mkdir()
        (project / 'upstream').rename(child)
        target['contexts']['upstream'] = 'vendor/upstream'
        current_file = child / 'model.py'
        current_bytes = current_file.read_bytes()
        head = child / '.git/HEAD'

        head.parent.mkdir()
        head.write_text('e' * 40 + '\n')
        pinned_revision = 'd' * 40
        pinned_bytes = b'PINNED_MODEL = True\n'

        self.git_checkouts[child] = self.git_checkouts[project] | {
            'PROOF_PROJECT': str(child),
            'PROOF_COMMITTED_SOURCE': json.dumps({'model.py': pinned_bytes.decode()}),
            'PROOF_SOURCE_REVISION': pinned_revision,
        }

        parent_git = image_build.source_git
        initialized = False

        def source_git(repository_root, *arguments):
            if (repository_root == project) and ('-r' in arguments) and ('vendor/upstream' in arguments):
                return parent_git(repository_root, *arguments) + (
                    f'160000 commit {pinned_revision}\tmodel/unrequested\0'
                    f'160000 commit {pinned_revision}\tvendor/upstream\0'
                ).encode()

            if repository_root == child:
                if arguments == ('rev-parse', '--show-toplevel'):
                    return str(child if initialized else project).encode() + b'\n'

                if arguments == ('rev-parse', 'HEAD'):
                    return head.read_bytes()

            return parent_git(repository_root, *arguments)

        with patch.object(image_build, 'source_git', source_git), patch.object(context, 'source_git', source_git):
            with self.assertRaisesRegex(ValueError, 'Git selected checkout'):
                image_build.capture_target(
                    repository_root=project,
                    source_revision='a' * 40,
                    bake_target=target,
                    capture_directory=self.directory / 'uninitialized-capture',
                    release_root=release_root,
                    hub_inputs=release_root,
                )

            initialized = True
            (captured, inventory) = image_build.capture_target(
                repository_root=project,
                source_revision='a' * 40,
                bake_target=target,
                capture_directory=self.directory / 'pinned-capture',
                release_root=release_root,
                hub_inputs=release_root,
            )

            self.assertEqual(pinned_bytes, (pathlib.Path(captured['contexts']['upstream']) / 'model.py').read_bytes())

            self.assertIn(
                {'path': 'vendor/upstream/model.py', 'mode': '100644', 'sha256': hashlib.sha256(pinned_bytes).hexdigest()},
                inventory,
            )

            self.assertIn({'path': 'vendor/upstream', 'mode': '160000', 'revision': pinned_revision}, inventory)
            unopened = pathlib.Path(captured['contexts']['model']) / 'unrequested'

            self.assertEqual([], list(unopened.iterdir()))
            self.assertEqual(0o755, unopened.stat().st_mode & 0o777)
            self.assertEqual(current_bytes, current_file.read_bytes())
            self.assertEqual('e' * 40 + '\n', head.read_text())

    def current_image_fixture(self, *, sdk_context=None, root_ignore=None, prepare_inputs: Callable[[pathlib.Path, str], dict] | None = None):
        (project, release_root, bake_target) = self.context_capture_fixture()

        if root_ignore is not None:
            bake_target = {'context': '.', 'dockerfile': 'Dockerfile', 'contexts': {'model': 'model'}}
            self.commit_fixture_source(project, filename='.dockerignore', contents=root_ignore)

        if sdk_context is not None:
            bake_target['contexts']['hub'] = str(release_root / sdk_context)

        hub_pin = read_record(project / 'hub/release.json')
        engine = 'unix:///fixture.sock'
        request = {'profile': 'worker', 'engine': engine, 'revision': 'a' * 40, 'hub': hub_pin, 'dependencies': []}
        build_run = allocate_run(project, 'build', request, 'images.json')

        shutil.copytree(release_root / 'images', build_run / 'inputs/hub/images')
        self.enterContext(patch.dict(os.environ, {'HUB_RELEASE_ROOT': str(release_root)}))

        service = {
            'image': 'fixture:worker',
            'build': {'context': bake_target['context']},
            'x-package': {
                'project': '../pyproject.toml',
                'lock': '../pylock.toml',
                'base': 'sha256:' + 'c' * 64,
                'os-packages': {'lock': '../os-packages.lock', 'packages': ['libexample']},
            },
        }

        if prepare_inputs is not None:
            service['x-build-inputs'] = prepare_inputs(project, engine)

        write_record(build_run / 'inputs/compose.json', {'x-build-targets': {'worker': service}})
        write_record(build_run / 'inputs/target.json', {'target': {'worker': bake_target}})
        write_record(build_run / 'inputs/sources.json', {'contexts': []})
        os_lock = project / 'os-packages.lock'

        os_lock.write_text('libexample=1\n')
        (build_run / 'inputs/os-packages.lock').write_bytes(os_lock.read_bytes())

        write_record(
            build_run / 'inputs/package.json',
            {
                'input_hashes': {'pyproject.toml': artifacts.digest(project / 'pyproject.toml')},
                'base-id': 'sha256:' + 'c' * 64,
                'lock': 'pylock.toml',
                'previous_lock_sha256': artifacts.digest(project / 'pylock.toml'),
                'os-packages': 'os-packages.lock',
            },
        )

        write_record(build_run / 'inputs/base-observed', {'id': 'sha256:' + 'c' * 64, 'os': 'linux', 'architecture': 'amd64'})
        captured_inputs = build_run / 'inputs'

        prepare_installation(build_run, [('fixture-1.0-py3-none-any.whl', b'fixture wheel')])
        image_build.complete_environment.install_wheels(repository_root=project, run_directory=build_run, wheel_pool=build_run / 'pool')
        archive_context = captured_inputs / 'os_packages'

        archive_context.mkdir(mode=0o700)
        (archive_context / 'fixture.deb').write_bytes(b'fixture archive')
        write_record(captured_inputs / 'os-archives.json', {'fixture.deb': artifacts.digest(archive_context / 'fixture.deb')})

        image_build.capture_contexts(repository_root=project, run_directory=build_run, profile_name='worker')

        published_id = 'sha256:' + 'b' * 64

        (build_run / 'inputs/image.id').write_text(published_id + '\n')
        publish_images(project, build_run, build_run / 'inputs/image.id', ['fixture:worker'])
        published_run = build_run.with_name(build_run.name.removesuffix('.in-progress'))

        def selection(revision='a' * 40):
            selection_run = allocate_run(
                project,
                'deployment',
                request | {'revision': revision, 'hub': read_record(project / 'hub/release.json')},
                'deployment.json',
            )

            current_release = pathlib.Path(os.environ['HUB_RELEASE_ROOT'])

            shutil.copytree(current_release / 'images', selection_run / 'inputs/hub/images')
            inputs = selection_run / 'inputs/image-selection/worker'

            inputs.mkdir(parents=True)
            selected_target = json.loads(json.dumps(bake_target))
            if root_ignore is None:
                selected_target['dockerfile'] = str(current_release / 'images/python.Dockerfile')

            if sdk_context is not None:
                selected_target['contexts']['hub'] = str(current_release / sdk_context)

            write_record(inputs / 'target.json', {'target': {'worker': selected_target}})
            write_record(selection_run / 'inputs/images.json', {'x-build-targets': {'worker': service}})

            return selection_run

        return (project, engine, published_id, published_run, selection)

    def commit_fixture_source(self, project: pathlib.Path, *, filename: str, contents: str) -> None:
        """Keep fixture Git objects and working bytes in agreement."""
        (project / filename).write_text(contents)
        committed_sources = json.loads(self.git_checkouts[project]['PROOF_COMMITTED_SOURCE'])
        committed_sources[filename] = contents
        self.git_checkouts[project]['PROOF_COMMITTED_SOURCE'] = json.dumps(committed_sources)

    def test_root_context_reuses_image_across_host_pins_but_checks_actual_sources(self) -> None:
        """A deny-all context still binds its recipe, allowlist and independent named inputs."""
        rules = '**\n!payload.py\n!upstream/model.py\n'
        (project, engine, expected, published, selection) = self.current_image_fixture(root_ignore=rules)
        inventory = read_record(published / 'inputs/sources.json')['contexts']
        inputs = {'.dockerignore', 'Dockerfile', 'payload.py', 'model/binding.py', 'upstream/model.py'}

        self.assertEqual(inputs, {member['path'] for member in inventory})

        pin = read_record(project / 'hub/release.json') | {'version': '1.2.4', 'archive_sha256': 'd' * 64}

        self.commit_fixture_source(project, filename='hub/release.json', contents=json.dumps(pin))
        self.commit_fixture_source(project, filename='upstream/provider.py', contents='unrelated')
        self.assertEqual(expected, image_build.current_build_image(project, 'worker', engine, selection_run=selection()))

        for filename in sorted(inputs):
            with self.subTest(filename=filename):
                original = (project / filename).read_text()

                self.commit_fixture_source(project, filename=filename, contents=original + '# changed\n')

                with self.assertRaisesRegex(ValueError, 'source contexts'):
                    image_build.current_build_image(project, 'worker', engine, selection_run=selection())

                self.commit_fixture_source(project, filename=filename, contents=original)

    def test_root_context_obeys_recipe_precedence_and_keeps_ambiguous_inputs(self) -> None:
        """Only literal bounds can reduce a root. Named contexts remain independent."""
        (project, _, _) = self.context_capture_fixture()

        self.commit_fixture_source(project, filename='.dockerignore', contents='*\n!hub/\n')
        self.commit_fixture_source(project, filename='é.py', contents='unrelated')

        for (scenario, rules, includes_pin) in (
            ('literal', '# comment\n*\n!model/\n!model/**/*.py\n!absent/\n', False),
            ('explicit', '**\n!hub/\n!model/\n', True),
            ('unicode', '**\n!é.py\n', True),
            ('wildcard', '**\n!*/release.json\n', True),
            ('traversal', '**\n!model/../hub/\n', True),
            ('ordinary', 'model/\n', True),
        ):
            with self.subTest(scenario=scenario):
                self.commit_fixture_source(project, filename='Dockerfile.dockerignore', contents=rules)
                (captured, _) = image_build.capture_target(
                    repository_root=project,
                    source_revision='a' * 40,
                    bake_target={'context': '.', 'contexts': {'upstream': 'upstream'}},
                    capture_directory=self.directory / scenario,
                )
                captured_root = pathlib.Path(captured['context'])

                self.assertEqual(includes_pin, (captured_root / 'hub/release.json').exists())
                self.assertTrue((captured_root / 'model/binding.py').is_file())
                self.assertTrue((captured_root / 'upstream/model.py').is_file())
                self.assertEqual(rules, (captured_root / 'Dockerfile.dockerignore').read_text())

    def test_current_image_reuses_unchanged_inputs_across_host_releases_and_paths(self):
        (project, engine, expected, published_run, selection) = self.current_image_fixture()
        prior_inputs = {path.name: path.read_bytes() for path in (published_run / 'inputs').iterdir() if path.is_file()}
        current_release = self.directory / 'new release'

        shutil.copytree(pathlib.Path(os.environ['HUB_RELEASE_ROOT']) / 'images', current_release / 'images')
        (current_release / 'unrelated-host-tool.py').write_text('HOST_ONLY = True\n')
        pin_path = project / 'hub/release.json'
        pin = read_record(pin_path) | {'version': '1.2.4', 'archive_sha256': 'd' * 64, 'manifest_sha256': 'e' * 64}

        write_record(pin_path, pin)

        with patch.dict(os.environ, {'HUB_RELEASE_ROOT': str(current_release)}):
            selection_run = selection()
            target_path = selection_run / 'inputs/image-selection/worker/target.json'
            target_record = read_record(target_path)
            target_record['target']['worker']['tags'] = ['fixture:new-output-tag']

            write_record(target_path, target_record)
            provenance = selection_run / 'inputs/image.source.json'

            self.assertEqual(
                expected,
                image_build.current_build_image(
                    project,
                    'worker',
                    engine,
                    selection_run=selection_run,
                    provenance_path=provenance
                ),
            )

        self.assertEqual(published_run.name, read_record(provenance)['run'])

        self.assertEqual(
            prior_inputs,
            {
                path.name: path.read_bytes()
                for path in (published_run / 'inputs').iterdir()
                if path.is_file()
            },
        )

        self.assertFalse((published_run / 'inputs/hub').exists())
        self.assertTrue((published_run / 'inputs/base-observed').is_file())

    def test_current_image_rejects_changed_sdk_recipe_and_generated_environment_stage(self):
        (project, engine, _expected, published_run, selection) = self.current_image_fixture()
        recipe = pathlib.Path(os.environ['HUB_RELEASE_ROOT']) / 'images/python.Dockerfile'
        original_recipe = recipe.read_bytes()

        recipe.write_bytes(original_recipe + b'\n'
            b'ENV REPLAY_EVIDENCE=changed\n')

        with self.assertRaisesRegex(ValueError, 'SDK build inputs'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        recipe.write_bytes(original_recipe)
        plan_path = published_run / 'inputs/bake.json'
        plan = read_record(plan_path)
        plan['target']['worker-environment']['args']['PYTHON_BASE'] = 'sha256:' + 'd' * 64

        write_record(plan_path, plan)
        request_path = published_run / 'inputs/request.json'

        write_record(request_path, read_record(request_path) | {'bake_sha256': artifacts.digest(plan_path)})

        with self.assertRaisesRegex(ValueError, 'effective build plan'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_current_image_replays_the_current_environment_builder(self):
        (project, engine, _expected, _published_run, selection) = self.current_image_fixture()
        original_builder = image_build._environment_targets

        def changed_builder(*arguments, **options):
            targets = original_builder(*arguments, **options)
            targets['worker-environment']['network'] = 'host'

            return targets

        with patch.object(image_build, '_environment_targets', autospec=True, side_effect=changed_builder):
            with self.assertRaisesRegex(ValueError, 'effective build plan'):
                image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_current_image_ignores_unconsumed_environment_helper_bytes(self):
        (project, engine, expected, _published_run, selection) = self.current_image_fixture()
        helper_source = self.directory / 'complete_environment.py'

        helper_source.write_bytes(
            pathlib.Path(image_build.complete_environment.__file__).read_bytes() + b'\n'
            b'# Host-only review display change.\n'
        )

        with patch.object(image_build.complete_environment, '__file__', str(helper_source)):
            self.assertEqual(
                expected,
                image_build.current_build_image(project, 'worker', engine, selection_run=selection()),
            )

    def test_current_image_rejects_changed_installation_projection_without_payloads(self) -> None:
        """Replay both file content and mode after the installed payload has been compacted."""
        (project, engine, _expected, published_run, selection) = self.current_image_fixture()
        request_path = published_run / 'inputs/request.json'
        original_request = request_path.read_bytes()

        self.assertFalse((published_run / 'inputs/installation').exists())

        for layer_name in ('portable', 'os_packages'):
            with self.subTest(layer=layer_name):
                prior_request = json.loads(original_request)
                prior_files = prior_request['shared_inputs']['environment'][layer_name]['files']

                if layer_name == 'portable':
                    prior_files['install.txt']['text'] += '# Prior installation output\n'
                else:
                    prior_files['fixture.deb']['mode'] = 0o600

                write_record(request_path, prior_request)

                with self.assertRaisesRegex(image_build.NoMatchingBuildError, 'SDK build inputs'):
                    image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_current_image_keeps_conservative_builder_check_for_legacy_records(self):
        (project, engine, expected, published_run, selection) = self.current_image_fixture()
        request_path = published_run / 'inputs/request.json'
        request = read_record(request_path)

        del request['environment_inputs']
        shared_inputs = request['shared_inputs']

        del shared_inputs['environment']
        shared_inputs['environment_builder'] = artifacts.digest(pathlib.Path(image_build.complete_environment.__file__))

        write_record(request_path, request)

        self.assertEqual(
            expected,
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())
        )

        helper_source = self.directory / 'legacy-builder.py'

        helper_source.write_text('# No historical output receipt is available\n')

        with patch.object(image_build.complete_environment, '__file__', str(helper_source)):
            with self.assertRaisesRegex(ValueError, 'SDK build inputs'):
                image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_current_image_compares_only_the_declared_sdk_subtree(self):
        (project, engine, expected, _published_run, selection) = self.current_image_fixture(sdk_context='images')
        current_release = pathlib.Path(os.environ['HUB_RELEASE_ROOT'])

        (current_release / 'unrelated-host-tool.py').write_text('HOST_ONLY = True\n')

        self.assertEqual(
            expected,
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())
        )

        (current_release / 'images/new-context-input').write_text('BUILD_INPUT = True\n')

        with self.assertRaisesRegex(ValueError, 'SDK build inputs'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_current_image_survives_unrelated_changes_and_later_failed_attempt(self):
        (project, engine, expected, published_run, selection) = self.current_image_fixture()

        self.commit_fixture_source(project, filename='unrelated.md', contents='Unrelated to either named context.\n')
        self.git_checkouts[project]['PROOF_SOURCE_REVISION'] = 'e' * 40

        failed_run = allocate_run(
            project,
            'build',
            {'profile': 'worker', 'engine': engine, 'revision': 'a' * 40, 'dependencies': []},
            'images.json',
        )

        complete_run(project, failed_run, {'exit_status': 17}, 'failure')

        # A previous hub's successful record need not have this hub's capture
        # layout. It cannot replace the still-current image or break selection.
        previous_hub = read_record(project / 'hub/release.json')

        previous_hub['archive_sha256'] = 'd' * 64

        previous_build = allocate_run(
            project,
            'build',
            {'profile': 'worker', 'engine': engine, 'revision': 'a' * 40, 'hub': previous_hub, 'dependencies': []},
            'images.json',
        )

        previous_id = previous_build / 'inputs/image.id'

        previous_id.write_text('sha256:' + 'c' * 64 + '\n')
        publish_images(project, previous_build, previous_id, ['fixture:worker'])

        selection_run = selection('e' * 40)
        declaration_path = selection_run / 'inputs/images.json'
        declaration = read_record(declaration_path)

        declaration['x-build-targets']['worker']['x-package'].update(
            {
                'groups': [],
                'resolver': 'sha256:' + 'd' * 64,
                'project': '.././pyproject.toml',
            }
        )

        declaration_path.write_text(json.dumps(declaration))
        tool_path = project / 'builds/wheelhouse-release.json'
        tool = read_record(tool_path)
        tool['sha256'] = 'd' * 64

        tool_path.write_text(json.dumps(tool))
        provenance = selection_run / 'inputs/image.source.json'

        self.assertEqual(
            expected,
            image_build.current_build_image(
                project,
                'worker',
                engine,
                selection_run=selection_run,
                provenance_path=provenance,
            ),
        )

        self.assertEqual(published_run.name, read_record(provenance)['run'])

    def test_current_image_skips_build_runs_with_released_or_retired_facts(self):
        """Released payload and confirmed-absent IDs cannot be selected as current images."""
        (project, engine, expected, published_run, selection) = self.current_image_fixture()
        output_path = published_run / 'images.json'
        original_facts = read_record(output_path)

        for released_fact in ('inputs_released', 'images_retired'):
            with self.subTest(released_fact=released_fact):
                write_record(output_path, original_facts | {released_fact: True})

                with self.assertRaisesRegex(ValueError, 'released or retired evidence'):
                    image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        write_record(output_path, original_facts)

        newer = allocate_run(project, 'build', read_record(published_run / 'inputs/request.json'), 'images.json')
        receipt = newer / 'inputs/image.id'

        receipt.write_text('sha256:' + 'c' * 64 + '\n')
        publish_images(project, newer, receipt, ['fixture:worker'])
        newer = newer.with_name(newer.name.removesuffix('.in-progress'))
        newer_output = newer / 'images.json'
        newer_facts = read_record(newer_output)

        for released_fact in ('inputs_released', 'images_retired'):
            with self.subTest(newest_released_fact=released_fact):
                write_record(newer_output, newer_facts | {released_fact: True})

                self.assertEqual(
                    expected,
                    image_build.current_build_image(project, 'worker', engine, selection_run=selection()),
                )

    def test_current_image_skips_missing_legacy_history_but_preserves_integrity_failures(self) -> None:
        """Pruned history is unusable; corrupt history and missing protected evidence still fail."""
        (project, engine, _expected, historical_run, selection) = self.current_image_fixture()

        newer_run = allocate_run(
            project,
            'build',
            read_record(historical_run / 'inputs/request.json'),
            'images.json',
        )

        shutil.copytree(historical_run / 'inputs', newer_run / 'inputs', dirs_exist_ok=True)
        inventory_path = newer_run / 'inputs/sources.json'

        write_record(inventory_path, {'contexts': []})
        request_path = newer_run / 'inputs/request.json'

        write_record(request_path, read_record(request_path) | {'source_sha256': artifacts.digest(inventory_path)})
        receipt = newer_run / 'inputs/image.id'

        receipt.write_text('sha256:' + 'c' * 64 + '\n')
        publish_images(project, newer_run, receipt, ['fixture:worker'])
        newer_run = newer_run.with_name(newer_run.name.removesuffix('.in-progress'))

        for filename in ('sources.json', 'os-packages.lock'):
            with self.subTest(missing_history=filename):
                evidence_path = historical_run / 'inputs' / filename
                original_bytes = evidence_path.read_bytes()

                evidence_path.unlink()

                with self.assertRaisesRegex(ValueError, 'no successful retained image matches'):
                    image_build.current_build_image(project, 'worker', engine, selection_run=selection())

                evidence_path.write_bytes(original_bytes)

        historical_declaration = historical_run / 'inputs/compose.json'

        historical_declaration.write_text('{broken json')

        with self.assertRaises(json.JSONDecodeError):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        (newer_run / 'inputs/sources.json').unlink()

        with self.assertRaises(FileNotFoundError):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_incomplete_receipt_cannot_hide_changed_package_inputs(self) -> None:
        """Incomplete evidence must block selection and automatic rebuilding."""
        (project, engine, _expected, published, selection) = self.current_image_fixture()
        package_path = published / 'inputs/package.json'
        receipt = read_record(package_path)

        for (dependency, omitted) in (
            ('pyproject.toml', receipt | {'input_hashes': {}}),
            ('os-packages.lock', {key: value for (key, value) in receipt.items() if key != 'os-packages'}),
        ):
            with self.subTest(dependency=dependency):
                write_record(package_path, omitted)
                dependency_file = project / dependency
                original_bytes = dependency_file.read_bytes()
                dependency_file.write_bytes(original_bytes + b'\n')

                try:
                    with self.assertRaises(ValueError) as rejected:
                        image_build.current_build_image(project, 'worker', engine, selection_run=selection())
                finally:
                    dependency_file.write_bytes(original_bytes)

                self.assertNotIsInstance(rejected.exception, image_build.NoMatchingBuildError)
                self.assertIn(dependency, str(rejected.exception))

    def test_current_image_explains_changed_source_dependency_recipe_and_hub(self):
        (project, engine, _expected, _published_run, selection) = self.current_image_fixture()

        for (relative_name, rejected_input) in (
            ('model/binding.py', 'Selected source differs from commit'),
            ('pyproject.toml', r'dependency inputs .*pyproject\.toml'),
            ('pylock.toml', 'complete environment lock'),
            ('os-packages.lock', 'OS package lock'),
        ):
            with self.subTest(changed_input=relative_name):
                source = project / relative_name
                original = source.read_bytes()

                source.write_bytes(original + b'\n')

                try:
                    with self.assertRaisesRegex(ValueError, rejected_input):
                        image_build.current_build_image(project, 'worker', engine, selection_run=selection())
                finally:
                    source.write_bytes(original)

        selection_run = selection()
        target_path = selection_run / 'inputs/image-selection/worker/target.json'
        target_record = read_record(target_path)
        target_record['target']['worker']['args'] = {'SCIENTIFIC_MODE': 'changed'}

        target_path.unlink()
        write_record(target_path, target_record)

        with self.assertRaisesRegex(ValueError, 'effective build plan'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection_run)

        selection_run = selection()
        pin_path = project / 'hub/release.json'
        pin = read_record(pin_path)
        pin['archive_sha256'] = 'd' * 64

        pin_path.write_text(json.dumps(pin))

        with self.assertRaisesRegex(ValueError, 'different hub release'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection_run)

    def test_current_image_reports_other_release_candidates_without_reading_their_layout(self):
        (project, engine, _expected, published_run, selection) = self.current_image_fixture()
        request_path = published_run / 'inputs/request.json'
        request = read_record(request_path)
        request['hub'] = request['hub'] | {'archive_sha256': 'd' * 64}

        del request['shared_inputs']

        write_record(request_path, request)
        (published_run / 'inputs/compose.json').write_text('PRIVATE-OLD-LAYOUT-CANARY')

        with self.assertRaises(ValueError) as refusal:
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        message = str(refusal.exception)

        self.assertIn("profile_name='worker'", message)
        self.assertIn('candidate_count=1', message)
        self.assertIn('host_release=', message)
        self.assertIn("rejection_reasons=['missing shared build inputs']", message)
        self.assertNotIn('PRIVATE-OLD-LAYOUT-CANARY', message)

    def test_current_image_reports_changed_committed_source_contexts(self):
        (project, engine, _expected, _published_run, selection) = self.current_image_fixture()
        self.commit_fixture_source(project, filename='model/binding.py', contents='MODEL = "changed committed source"\n')

        with self.assertRaisesRegex(ValueError, 'source contexts'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

    def test_later_source_inventory_cannot_qualify_an_older_image(self) -> None:
        """An inventory from a later commit can agree with the checkout while naming the wrong image."""
        (checkout, docker_endpoint, _image_id, published_build, begin_selection) = self.current_image_fixture()
        source_name = 'model/binding.py'

        self.commit_fixture_source(checkout, filename=source_name, contents='MODEL = "later"\n')
        inventory_path = published_build / 'inputs/sources.json'
        source_inventory = read_record(inventory_path)
        model_binding = next(entry for entry in source_inventory['contexts'] if entry['path'] == source_name)
        model_binding['sha256'] = artifacts.digest(checkout / source_name)

        write_record(inventory_path, source_inventory)

        with self.assertRaisesRegex(ValueError, 'sources.json.*SHA-256') as integrity_error:
            image_build.current_build_image(checkout, 'worker', docker_endpoint, selection_run=begin_selection())

        self.assertNotIsInstance(integrity_error.exception, image_build.NoMatchingBuildError)

    def test_later_build_target_cannot_qualify_an_older_image(self) -> None:
        """A matching Bake argument can conceal that the original build used a different package."""
        (checkout, docker_endpoint, _image_id, published_build, begin_selection) = self.current_image_fixture()
        selection_run = begin_selection()
        prior_plan = published_build / 'inputs/bake.json'
        current_plan = selection_run / 'inputs/image-selection/worker/target.json'

        for plan_path in (prior_plan, current_plan):
            bake_plan = read_record(plan_path)
            bake_plan['target']['worker'].setdefault('args', {})['UPSTREAM_PACKAGE'] = 'another_package'

            write_record(plan_path, bake_plan)

        with self.assertRaisesRegex(ValueError, 'bake.json.*SHA-256') as integrity_error:
            image_build.current_build_image(checkout, 'worker', docker_endpoint, selection_run=selection_run)

        self.assertNotIsInstance(integrity_error.exception, image_build.NoMatchingBuildError)

    def test_selection_cannot_borrow_a_matching_build_from_another_engine(self) -> None:
        """A valid image on the caller's engine cannot override the recorded operation."""
        (project, engine, _expected, _published, selection) = self.current_image_fixture()
        selection_run = selection()
        request_path = selection_run / 'inputs/request.json'

        write_record(request_path, read_record(request_path) | {'engine': 'unix:///another.sock'})

        with self.assertRaisesRegex(ValueError, 'recorded engine'):
            image_build.current_build_image(project, 'worker', engine, selection_run=selection_run)

    def test_multiple_lock_selections_are_rejected_before_application(self) -> None:
        with self.assertRaisesRegex(ValueError, 'at most one'):
            image_build.main(['apply', 'checkout', 'operation', 'first', 'second'])

    def test_current_image_reports_no_successful_candidates_without_claiming_changed_inputs(self):
        (project, engine, _expected, published_run, selection) = self.current_image_fixture()

        shutil.rmtree(published_run)

        with self.assertRaises(image_build.NoMatchingBuildError) as refusal:
            image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        self.assertIn('candidate_count=0', str(refusal.exception))
        self.assertIn('No successful build was retained', str(refusal.exception))
        self.assertNotIn('First failed checks', str(refusal.exception))

    def test_current_image_compares_borrowed_bytes_and_consumed_facts_without_run_names(self):
        """Borrowed inputs must match the bytes and arguments captured at build time."""

        def producer(checkout_root: pathlib.Path, engine_endpoint: str, payload='GENERATED = 1\n', identity='same'):
            producer_scope = {'operation': 'prepare', 'profile': 'artifact'}
            producer_request = producer_scope | {'engine': engine_endpoint, 'revision': 'a' * 40, 'dependencies': []}
            run = allocate_run(checkout_root, producer_scope['operation'], producer_request, 'prepared.json')
            directory = run / 'outputs/source'
            tool_directory = run / 'outputs/tools'

            directory.mkdir(parents=True)
            (directory / 'generated.py').write_text(payload)
            tool_directory.mkdir()
            (tool_directory / 'script').touch()
            (tool_directory / 'command').symlink_to('script')
            complete_run(checkout_root, run, {'identity': identity}, 'success')

            return {
                'artifact': producer_scope | {'path': 'outputs/source', 'args': {'ARTIFACT_ID': 'identity'}},
                'tools': producer_scope | {'path': 'outputs/tools'},
            }

        (project, engine, expected, build_run, selection) = self.current_image_fixture(prepare_inputs=producer)
        build_inputs = build_run / 'inputs'
        build_contexts = read_record(build_inputs / 'bake.json')['target']['worker']['contexts']
        original = pathlib.Path(build_contexts['artifact'])
        tool_link = pathlib.Path(build_contexts['tools']) / 'command'

        def selected():
            return image_build.current_build_image(project, 'worker', engine, selection_run=selection())

        self.assertEqual([original.parent.parent.name], read_record(build_inputs / 'request.json')['dependencies'])
        self.assertEqual(expected, selected())
        tool_link.unlink()
        tool_link.symlink_to('../source/generated.py')

        with self.assertRaisesRegex(ValueError, 'relative link'):
            selected()

        tool_link.unlink()
        tool_link.symlink_to('./script')

        with self.assertRaisesRegex(image_build.NoMatchingBuildError, 'producer outputs'):
            selected()

        tool_link.unlink()
        tool_link.symlink_to('script')
        (original / 'generated.py').write_text('GENERATED = 2\n')

        with self.assertRaisesRegex(ValueError, 'no successful retained image matches'):
            selected()

        (original / 'generated.py').write_text('GENERATED = 1\n')
        producer(project, engine)
        self.assertEqual(expected, selected())

        clean_runs(project)

        self.assertFalse((build_run / 'inputs/source-capture').exists())

        retained_files = {input_path.name for input_path in build_inputs.iterdir() if input_path.is_file()}

        self.assertLessEqual(
            {'request.json', 'compose.json', 'sources.json', 'target.json', 'bake.json', 'package.json', 'os-packages.lock', 'image.id'},
            retained_files,
        )

        self.assertTrue(original.is_dir())
        self.assertEqual('GENERATED = 1\n', (original / 'generated.py').read_text())
        self.assertEqual(expected, selected())

        producer(project, engine, payload='GENERATED = 2\n')

        with self.assertRaisesRegex(ValueError, 'no successful retained image matches'):
            selected()

        producer(project, engine, identity='different')

        with self.assertRaisesRegex(ValueError, 'no successful retained image matches'):
            selected()

    def test_deployment_selects_repeated_and_missing_roles_from_one_history(self) -> None:
        """A missing profile must not make its peers re-read or lose retained evidence."""
        (_project, _engine, worker_id, _published, selection) = self.current_image_fixture()
        selection_run = selection()
        inputs = selection_run / 'inputs'
        targets = inputs / 'image-selection'
        declarations = read_record(inputs / 'images.json')['x-build-targets']
        target = read_record(targets / 'worker/target.json')['target']['worker']

        declarations['reader'] = declarations['worker'] | {'image': 'fixture:reader'}

        write_record(inputs / 'images.json', {'x-build-targets': declarations})
        write_record(targets / 'services.json', {'input': 'reader', 'first': 'worker', 'second': 'worker'})
        write_record(targets / 'target.json', {'target': {'worker': target, 'reader': target}})
        (targets / 'engine.ids').write_text(worker_id + '\n')

        with patch.object(image_build, 'run_snapshot', wraps=image_build.run_snapshot) as history:
            image_build.main(['deployment-image-override', str(selection_run), '--build'])

        plan = read_record(selection_run / 'deployment.json')

        self.assertEqual({'worker': worker_id}, plan['matched'])
        self.assertEqual({'reader'}, set(plan['missing']))
        history.assert_called_once()

    def test_deployment_profiles_and_override_derive_the_actual_unique_role_mapping(self) -> None:
        """Shared services use one selected ID and external images keep their own."""
        auxiliary = 'sha256:' + 'c' * 64

        declarations = {
            'x-build-targets': {
                'provider': {'image': 'fixture:provider', 'build': {'context': 'provider'}},
                'worker-cpu': {'image': 'fixture:worker', 'build': {'context': 'worker'}},
            }
        }

        rendered = {
            'services': {
                'provider': {'image': 'fixture:provider'},
                'analysis': {'image': 'fixture:worker'},
                'second-analysis': {'image': 'fixture:worker'},
                'proxy': {'image': auxiliary},
            }
        }

        expected_ids = {'provider': 'sha256:' + 'a' * 64, 'worker-cpu': 'sha256:' + 'b' * 64}
        selection_run = self.directory / 'tmp/deployment'

        (selection_run / 'inputs').mkdir(parents=True)
        write_record(selection_run / 'inputs/rendered.json', rendered)
        write_record(selection_run / 'inputs/images.json', declarations)
        image_build.main(['deployment-profiles', str(selection_run)])

        self.assertEqual(
            ['provider', 'worker-cpu'],
            sorted((selection_run / 'inputs/image-selection/profiles.argv').read_bytes().decode().split('\0')[:-1]),
        )

        write_record(selection_run / 'inputs/request.json', {'engine': 'unix:///fixture.sock'})
        write_record(selection_run / 'inputs/image-selection/target.json', {'target': {}})

        with patch.object(image_build, '_deployment_images', return_value=(expected_ids, {})):
            image_build.main(['deployment-image-override', str(selection_run)])

        self.assertEqual(
            {
                'services': {
                    role: {
                        'image': expected_ids['provider' if role == 'provider' else 'worker-cpu'],
                        'pull_policy': 'never',
                    }
                    for role in ('provider', 'analysis', 'second-analysis')
                }
            },
            read_record(selection_run / 'inputs/images.override.json'),
        )

        inspection_arguments = selection_run / 'inputs/inspect.argv'

        image_build.main(
            [
                'deployment-inspection-images',
                str(selection_run),
                str(inspection_arguments),
                'fixture:worker',
                auxiliary,
                'fixture:provider',
                expected_ids['worker-cpu'],
            ]
        )

        self.assertEqual(
            [expected_ids['worker-cpu'], auxiliary, expected_ids['provider'], expected_ids['worker-cpu']],
            inspection_arguments.read_bytes().decode().split('\0')[:-1],
        )

        for unadmitted in ('unadmitted:local', 'sha256:' + 'd' * 64):
            with self.subTest(reference=unadmitted), self.assertRaisesRegex(ValueError, 'outside this run'):
                image_build.main(
                    ['deployment-inspection-images', str(selection_run), str(inspection_arguments), unadmitted]
                )

        declarations['x-build-targets']['ambiguous'] = declarations['x-build-targets']['worker-cpu']

        with self.assertRaisesRegex(ValueError, 'multiple built profiles'):
            image_build.deployment_build_profiles(rendered, declarations)

    def transaction_case(self, fixture, scenario_name, *, before_publication=None, **overrides):
        (project, _pool, environment, command) = fixture
        evidence = self.directory / scenario_name

        evidence.mkdir()
        prior_runs = set((project / "tmp").glob("*_build*"))
        environment = environment | {"PROOF_DIR": str(evidence)} | overrides
        stdout = evidence / "stdout"
        stderr = evidence / "stderr"

        with stdout.open("w") as output, stderr.open("w") as diagnostic:
            process = subprocess.Popen(
                command,
                env=environment,
                stdout=output,
                stderr=diagnostic,
                start_new_session=True
            )

            try:
                readiness = ["bake.ready", "publish.ready"] if overrides.get("PROOF_GATE_PUBLISH") else []

                if overrides.get("PROOF_CANCEL_BUILD"):
                    readiness = ["bake.ready"]

                for ready in readiness:
                    deadline = time.monotonic() + 15

                    while not (evidence / ready).exists():
                        if process.poll() is not None:
                            self.fail(
                                stderr.read_text()
                                + '\n'.join(
                                    call.read_text()
                                    for call in sorted((evidence / 'calls').glob('*.json'))
                                )
                                + ''.join(
                                    build_log.read_text()
                                    for build_log in (project / 'tmp').glob('*_build*/logs/build.log')
                                )
                            )

                        self.assertLess(time.monotonic(), deadline, stderr.read_text())
                        time.sleep(0.01)

                    with self.assertRaises(RuntimeError):
                        with directory_lease(project, exclusive=False):
                            self.fail("The transaction released its publication lease")

                    if (ready == "publish.ready") and (before_publication is not None):
                        (pending_run,) = set((project / "tmp").glob("*_build.in-progress")) - prior_runs

                        before_publication(pending_run)

                    if overrides.get("PROOF_CANCEL_BUILD"):
                        process.send_signal(signal.SIGTERM)
                    else:
                        (evidence / ready.replace(".ready", ".release")).touch()

                if not overrides.get("PROOF_GATE_PUBLISH") and not overrides.get("PROOF_CANCEL_BUILD"):
                    (evidence / "bake.release").touch()

                status = process.wait(timeout=20)
            finally:
                for release in ("bake.release", "publish.release", "start.release", "rm.release"):
                    (evidence / release).touch()

                if process.poll() is None:
                    process.send_signal(signal.SIGTERM)

                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=5)

        private_paths = evidence / "private-paths"

        if private_paths.exists():
            for private_path_text in set(private_paths.read_text().splitlines()):
                owned = pathlib.Path(private_path_text)

                self.assertEqual(pathlib.Path("/tmp"), owned.parent)
                self.assertTrue(owned.name.startswith(("nmr-provider-tools.", "nmrnet-docker-client.")))
                self.addCleanup(shutil.rmtree, owned, ignore_errors=True)

        runs = set((project / "tmp").glob("*_build*")) - prior_runs
        runs.difference_update(
            prior.with_name(prior.name.removesuffix('.in-progress') + '.failed')
            for prior in prior_runs
        )

        self.assertEqual(1, len(runs), stderr.read_text())
        run = runs.pop()
        calls = [json.loads(call.read_text()) for call in sorted((evidence / 'calls').glob('*.json'))]

        return (status, run, calls, evidence)

    def test_retry_closes_only_the_interrupted_admitted_build(self):
        """A normal build retry leaves a failed wrapper and a selectable new output."""
        fixture = self.transaction_fixture()
        (status, interrupted, _, evidence) = self.transaction_case(
            fixture, 'lost-publication', PROOF_INTERRUPT_PUBLICATION='1',
        )
        self.assertNotEqual(0, status, (evidence / 'stderr').read_text())
        self.assertTrue(interrupted.name.endswith('.in-progress'))
        self.assertIn('Retry the same build on this engine', (evidence / 'stderr').read_text())
        self.assertTrue(read_record(interrupted / 'inputs/request.json')['temporary_images'])

        (status, retry, _, evidence) = self.transaction_case(fixture, 'retry-publication')
        self.assertEqual(0, status, (evidence / 'stderr').read_text())
        self.assertEqual('success', read_record(retry / 'images.json')['outcome'])
        self.assertFalse(interrupted.exists())
        archived = interrupted.with_name(interrupted.name.removesuffix('.in-progress') + '.failed')
        abandoned = read_record(archived / 'images.json')
        self.assertEqual('unknown', abandoned['original_effect_outcome'])
        self.assertNotIn('images', abandoned)

    def test_incomplete_worker_output_or_changed_pool_stops_before_bake(self) -> None:
        """Neither a partial selection nor changed bytes may become build inputs."""
        build_fixture = self.transaction_fixture()

        for (injected_failure, expected_diagnostic) in (
            ('PROOF_OMIT_SELECTION', 'extra entries after 0 checked wheels'),
            ('PROOF_REPLACE_WHEEL', 'retained_sha256='),
        ):
            with self.subTest(injected_failure=injected_failure):
                (build_status, build_run, engine_calls, test_outputs) = self.transaction_case(build_fixture, injected_failure, **{injected_failure: '1'})

                self.assertNotEqual(0, build_status)
                self.assertIn(expected_diagnostic, (test_outputs / 'stderr').read_text())
                self.assertFalse(any((engine_call[:2] == ['buildx', 'bake']) for engine_call in engine_calls))

                failed_build = read_record(build_run / 'images.json')

                self.assertEqual('failure', failed_build['outcome'])
                self.assertNotIn('images', failed_build)
                self.assertFalse(list((test_outputs / 'containers').iterdir()))

    def test_fixed_build_keeps_inputs_through_publication_then_compacts_their_copies(self):
        fixture = self.transaction_fixture()
        (project, pool, environment, command) = fixture

        # The real cold updater has already retained its successful bootstrap.
        retained_before = set((project / "tmp").iterdir())

        self.assertFalse(list((project / "tmp").glob("*_build*")))
        busy = self.directory / "busy"

        busy.mkdir()

        with directory_lease(project, exclusive=False):
            rejected = subprocess.run(
                command,
                env=environment | {"PROOF_DIR": str(busy)},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

        self.assertNotEqual(0, rejected.returncode)
        self.assertEqual(retained_before, set((project / "tmp").iterdir()))
        self.assertFalse((busy / 'calls').exists())
        inspected_runs = []

        def inspect_captured_inputs(pending_run):
            self.assertEqual({"fixture.whl"}, {path.name for path in (pending_run / "inputs/wheels").iterdir()})

            self.assertEqual(
                (pool / "fixture.whl").read_bytes(),
                (pending_run / "inputs/wheels/fixture.whl").read_bytes()
            )

            self.assertEqual(
                (project / "compose/images.yaml").read_bytes(),
                (pending_run / "inputs/declaration/compose/images.yaml").read_bytes(),
            )

            captured_source = pending_run / "inputs/source-capture/source"

            committed_sources = json.loads(environment["PROOF_COMMITTED_SOURCE"])
            captured_contexts = json.loads((pending_run / "inputs/sources.json").read_text())["contexts"]

            self.assertEqual(set(committed_sources), {context_member["path"] for context_member in captured_contexts})

            for context_member in captured_contexts:
                captured_bytes = (captured_source / context_member["path"]).read_bytes()

                self.assertEqual(committed_sources[context_member["path"]].encode(), captured_bytes)
                self.assertEqual(hashlib.sha256(captured_bytes).hexdigest(), context_member["sha256"])

            self.assertEqual((project / "payload.py").read_bytes(), (captured_source / "payload.py").read_bytes())
            checked_sha256 = hashlib.sha256((pool / 'fixture.whl').read_bytes()).hexdigest()

            self.assertEqual(
                f'file:///wheels/fixture.whl --hash=sha256:{checked_sha256}\n',
                (pending_run / 'inputs/installation/platform/install.txt').read_text(),
            )

            inspected_runs.append(pending_run)

        (status, run, calls, evidence) = self.transaction_case(
            fixture,
            "success",
            before_publication=inspect_captured_inputs,
            PROOF_GATE_PUBLISH="1",
        )

        self.assertEqual([run.with_name(run.name + ".in-progress")], inspected_runs)

        for payload_name in ('wheels', 'source-capture', 'hub', 'declaration', 'scratch'):
            capture_path = run / 'inputs' / payload_name

            self.assertFalse(
                capture_path.exists(),
                msg=f'{capture_path=} must be released after successful publication'
            )

        self.assertEqual(0, status, (evidence / "stderr").read_text())
        self.assertFalse(run.name.endswith((".failed", ".in-progress")))
        published = json.loads((run / "images.json").read_text())

        self.assertEqual({'sha256:' + 'b' * 64}, {image['id'] for image in published['images']})

        self.assertEqual(
            {'fixture:original', image_identity.build_output_tag(project, 'provider')},
            {
                image['tag']
                for image in published['images']
            },
        )

        self.assertIn(["image", "inspect", "--format", "{{.Id}}", "sha256:" + "a" * 64], calls)
        workers = [call for call in calls if call[0] == "create"]

        self.assertEqual(1, len(workers))
        self.assertIn("--requirements", workers[0])
        invocation_source = run.with_name(run.name + ".in-progress") / "inputs/source-capture/source"

        self.assertEqual(
            str(invocation_source),
            json.loads((run / "inputs/bake.json").read_text())["target"]["provider"]["context"]
        )

        self.assertFalse(list((evidence / "containers").iterdir()))

    def test_build_publication_keeps_only_attributed_manifest_aliases_when_image_id_differs(self) -> None:
        """Native manifest names survive publication without claiming prior aliases."""
        fixture = self.transaction_fixture()
        manifest_digest = 'sha256:' + 'a' * 64
        native_alias = 'fixture@' + manifest_digest
        foreign_alias = 'foreign/retained@' + manifest_digest

        for (previous_inventory, observed_aliases, expected_aliases) in (
            ([], [native_alias, foreign_alias], [native_alias]),
            ([{'Repository': 'fixture', 'Digest': manifest_digest}], [native_alias], []),
            (
                [
                    {'Repository': f'foreign/image-{index}', 'Digest': manifest_digest}
                    for index in range(100)
                ],
                [native_alias],
                [native_alias],
            ),
        ):
            with self.subTest(previous_inventory=previous_inventory):
                (status, run, _calls, evidence) = self.transaction_case(
                    fixture,
                    'native-alias-' + str(len(previous_inventory)),
                    PROOF_NATIVE_DIGESTS=json.dumps(observed_aliases),
                    PROOF_PREEXISTING_DIGESTS=json.dumps(previous_inventory),
                )

                self.assertEqual(0, status, (evidence / 'stderr').read_text())
                published_output = read_record(run / 'images.json')['images'][0]

                self.assertEqual('sha256:' + 'b' * 64, published_output['id'])
                self.assertEqual(expected_aliases, published_output.get('digests', []))

    def test_fixed_build_capture_failures_settle_before_any_engine_dispatch(self):
        fixture = self.transaction_fixture()
        (project, pool, _environment, _command) = fixture
        lock = project / "pylock.toml"
        tool = pool / "wheelhouse.pyz"

        for (failure_kind, build_input, invalid_bytes) in (
            ("missing-lock", lock, None),
            ("stale-lock", lock, b'{"project-sha256":"changed"}'),
            ("missing-tool", tool, None),
            ("corrupt-tool", tool, b"corrupt tool bytes"),
            ("missing-pool", pool, None),
        ):
            with self.subTest(kind=failure_kind):
                original_input = build_input.rename(self.directory / 'original')
                try:
                    if invalid_bytes is not None:
                        build_input.write_bytes(invalid_bytes)
                    (status, run, calls, evidence) = self.transaction_case(fixture, failure_kind)
                finally:
                    original_input.replace(build_input)

                self.assertNotEqual(0, status)
                self.assertTrue(run.name.endswith(".failed"), (evidence / "stderr").read_text())
                self.assertTrue(all((call[0] == "compose") for call in calls), calls)
                self.assertEqual("failure", json.loads((run / "images.json").read_text())["outcome"])

                if failure_kind == "missing-pool":
                    self.assertIn('Set WHEELHOUSE to an existing', (evidence / "stderr").read_text())
                elif failure_kind in ("missing-lock", "stale-lock"):
                    self.assertEqual(
                        (project / "pyproject.toml").read_bytes(),
                        (run / "inputs/intent/pyproject.toml").read_bytes(),
                    )

    def test_failed_build_input_inspection_settles_before_tagging(self) -> None:
        """A stale acquisition or unreachable engine must leave the checkout ready for retry."""
        build_fixture = self.transaction_fixture()
        checkout = build_fixture[0]

        for (failure_mode, docker_environment, expected_hint) in (
            ('base', {'PROOF_BASE_FAILURE': '1'}, 'make images/acquire'),
            ('missing', {'PROOF_INSPECT_FAILURE': 'No such image'}, 'make images/acquire'),
            ('offline', {'PROOF_INSPECT_FAILURE': 'Cannot connect to the Docker daemon'}, 'Check Docker access'),
            ('wrong', {'PROOF_INPUT_ID': 'sha256:' + 'f' * 64}, 'did not confirm'),
        ):
            with self.subTest(failure_mode=failure_mode):
                (exit_status, build_run, docker_calls, proof_directory) = self.transaction_case(
                    build_fixture,
                    failure_mode,
                    **docker_environment,
                )

                operator_error = (proof_directory / 'stderr').read_text()

                self.assertNotEqual(0, exit_status)
                self.assertTrue(build_run.name.endswith('.failed'), operator_error)
                self.assertIn(expected_hint, operator_error)
                self.assertNotIn(['image', 'tag'], [argv[:2] for argv in docker_calls])
                self.assertFalse(list((proof_directory / 'containers').iterdir()))

                if private_cause := docker_environment.get('PROOF_INSPECT_FAILURE'):
                    self.assertEqual(1, exit_status)
                    self.assertIn('logs/build-input.stderr', operator_error)
                    self.assertNotIn(private_cause, operator_error)
                    self.assertEqual(private_cause, (build_run / 'logs/build-input.stderr').read_text().strip())

        with directory_lease(checkout, exclusive=True):
            self.assertFalse(list((checkout / 'tmp').glob('*.in-progress')))

        (exit_status, _, _, proof_directory) = self.transaction_case(build_fixture, 'retry')

        self.assertEqual(0, exit_status, (proof_directory / 'stderr').read_text())
        self.assertEqual({}, json.loads((proof_directory / 'image-aliases').read_text()))

    def test_missing_named_context_releases_only_the_earlier_alias(self) -> None:
        """A missing second image must not strand the first image's temporary tag."""

        (exit_status, build_run, docker_calls, proof_directory) = self.transaction_case(
            self.transaction_fixture(),
            'context',
            PROOF_MISSING_CONTEXT='1',
        )

        self.assertEqual(1, exit_status, (proof_directory / 'stderr').read_text())
        self.assertTrue(build_run.name.endswith('.failed'))
        self.assertIn('sha256:' + 'd' * 64, (proof_directory / 'stderr').read_text())
        self.assertEqual({}, json.loads((proof_directory / 'image-aliases').read_text()))
        self.assertEqual(1, [argv[:2] for argv in docker_calls].count(['image', 'tag']))

    def test_lost_tag_acknowledgement_still_protects_build_inputs(self) -> None:
        """A failed tag command can already have changed engine state."""

        (exit_status, build_run, docker_calls, proof_directory) = self.transaction_case(
            self.transaction_fixture(),
            'tag',
            PROOF_TAG_FAILURE='1',
        )

        self.assertNotEqual(0, exit_status)
        self.assertTrue(build_run.name.endswith('.in-progress'), (proof_directory / 'stderr').read_text())
        self.assertTrue(json.loads((proof_directory / 'image-aliases').read_text()))
        self.assertNotIn(['image', 'rm'], [argv[:2] for argv in docker_calls])

    def test_joined_failed_build_requires_every_exact_native_dependency_to_finish(self):
        fixture = self.transaction_fixture()
        app_ref = '720wodzsp8a2k7umklomtwj52'
        environment_ref = '9j2yk387ivfk5ziaj07brfrqp'

        terminal_history = {
            app_ref: {'Ref': app_ref, 'CompletedAt': 1796607252219547187, 'Status': 'failed'},
            environment_ref: {'Ref': environment_ref, 'CompletedAt': 1796607252242721938, 'Status': 'canceled'},
        }

        for (scenario_name, engine_history, scenario_overrides, settled) in (
            ('failed-and-canceled', terminal_history, {}, True),
            (
                'completed-and-failed',
                terminal_history | {environment_ref: terminal_history[environment_ref] | {'Status': 'completed'}},
                {},
                True,
            ),
            (
                'active-ref',
                terminal_history
                | {environment_ref: terminal_history[environment_ref] | {'Status': 'running', 'CompletedAt': None}},
                {},
                False,
            ),
            (
                'error-without-completion',
                terminal_history | {app_ref: terminal_history[app_ref] | {'CompletedAt': None}},
                {},
                False,
            ),
            ('missing-ref', {app_ref: terminal_history[app_ref]}, {}, False),
            ('failed-history-command', terminal_history, {'PROOF_HISTORY_STATUS': '13'}, False),
            ('wrong-ref', terminal_history | {app_ref: terminal_history[app_ref] | {'Ref': 'other'}}, {}, False),
            ('wrong-driver', terminal_history, {'PROOF_BUILD_DRIVER': 'docker-container'}, False),
            ('wrong-request', terminal_history, {'PROOF_BUILD_GROUP': json.dumps({'Targets': ['other']})}, False),
            ('missing-dependency', terminal_history, {'PROOF_BUILD_GROUP': json.dumps({'Refs': [app_ref]})}, False),
        ):
            with self.subTest(name=scenario_name):
                (status, run, calls, evidence) = self.transaction_case(
                    fixture,
                    scenario_name,
                    PROOF_BAKE_STATUS='7',
                    PROOF_BUILD_HISTORY=json.dumps(engine_history),
                    BUILDX_CONFIG=str(self.directory / 'ambient-buildx'),
                    **scenario_overrides,
                )

                self.assertEqual(7, status, (evidence / 'stderr').read_text())
                self.assertIn('original Bake solve failure', (run / 'logs/build.log').read_text())
                native_refs_directory = run / 'logs/native-buildx/refs'

                self.assertTrue((native_refs_directory / '__group__/sgesyv32l92ikfkhjnq4f7n4l').is_file())
                self.assertTrue((native_refs_directory / 'default/default' / app_ref).is_file())
                self.assertTrue((native_refs_directory / 'default/default' / environment_ref).is_file())
                self.assertFalse((self.directory / 'ambient-buildx').exists())

                if settled:
                    self.assertTrue(run.name.endswith('.failed'), (evidence / 'stderr').read_text())
                    self.assertEqual(7, json.loads((run / 'images.json').read_text())['exit_status'])
                    self.assertFalse(list((evidence / 'containers').iterdir()))
                    self.assertTrue(any((call[:2] == ['image', 'rm']) for call in calls))
                else:
                    self.assertTrue(run.name.endswith('.in-progress'), (evidence / 'stderr').read_text())
                    build_diagnostic = (evidence / 'stderr').read_text()

                    self.assertIn('logs/build.log', build_diagnostic)
                    self.assertIn('logs/build-reconciliation.log', build_diagnostic)

                    reconciliation = (run / 'logs/build-reconciliation.log').read_text()

                    self.assertTrue(reconciliation.strip())

                    if scenario_name == 'failed-history-command':
                        self.assertIn('status 13', reconciliation)
                        self.assertIn('logs/buildx-observed/', reconciliation)
                        self.assertIn('.json.stderr', reconciliation)

                    self.assertFalse((run / 'images.json').exists())
                    self.assertFalse(any((call[:2] == ['image', 'rm']) for call in calls))

    def test_canceled_join_uses_terminal_engine_refs_without_weakening_native_retirement(self):
        fixture = self.transaction_fixture()

        terminal_history = {
            reference: {'Ref': reference, 'CompletedAt': 1796607252242721938, 'Status': 'canceled'}
            for reference in ('720wodzsp8a2k7umklomtwj52', '9j2yk387ivfk5ziaj07brfrqp')
        }

        (status, run, calls, evidence) = self.transaction_case(
            fixture,
            'canceled-join',
            PROOF_CANCEL_BUILD='1',
            PROOF_BUILD_HISTORY=json.dumps(terminal_history),
        )

        self.assertEqual(143, status, (evidence / 'stderr').read_text())
        self.assertTrue(run.name.endswith('.failed'), (evidence / 'stderr').read_text())
        self.assertEqual(143, json.loads((run / 'images.json').read_text())['exit_status'])
        self.assertTrue((run / 'logs/native-buildx/refs/__group__/sgesyv32l92ikfkhjnq4f7n4l').is_file())
        self.assertTrue(any((call[:3] == ['buildx', 'history', 'inspect']) for call in calls))
        self.assertFalse(list((evidence / 'containers').iterdir()))

    def test_fixed_build_uncertain_bake_or_unadmitted_image_keeps_inputs_unpublished(self):
        fixture = self.transaction_fixture()

        for (name, overrides) in (
            ("failed-bake", {"PROOF_BAKE_STATUS": "7"}),
            ("malformed-manifest", {"PROOF_IDENTITY": "sha256:short"}),
            ("malformed-observation", {"PROOF_OBSERVED_ID": "sha256:short"}),
        ):
            with self.subTest(name=name):
                (status, run, _calls, evidence) = self.transaction_case(fixture, name, **overrides)

                self.assertNotEqual(0, status)

                if name == "failed-bake":
                    self.assertEqual(7, status)

                self.assertTrue(run.name.endswith(".in-progress"), (evidence / "stderr").read_text())
                self.assertFalse((run / "images.json").exists())
                self.assertTrue((run / "inputs/wheels/fixture.whl").is_file())
                self.assertTrue((run / "inputs/scratch/install.txt").is_file())
