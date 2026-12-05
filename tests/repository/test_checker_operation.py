"""Fault the production cleanup owner with an offline engine protocol fixture."""

from tools.container_guard import require_container

require_container()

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

from host.tools.work import checkout_image_lease
from tests.repository.quality.sources import ROOT


class CheckerOperationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.directory = pathlib.Path(temporary.name)
        self.engine = self.directory / "engine.sh"

        self.engine.write_text(r'''set -eu
printf '%s\n' "$1" >> "$PROBE_CALLS"
identifier=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$1" in
    create)
        shift
        while [[ $1 != --cidfile ]]; do shift; done
        printf '%s' "$identifier" > "$2"
        touch "$PROBE_STATE"
        printf '%s\n' "$identifier"
        if [[ $PROBE_SCENARIO == uncertain-create ]]; then exit 7; fi
        ;;
    start)
        if [[ $PROBE_SCENARIO == primary-failure ]]; then exit 23; fi
        if [[ $PROBE_SCENARIO == attachment-timeout ]]; then sleep 5; fi
        ;;
    ps)
        if [[ $PROBE_SCENARIO == enumeration-failure ]]; then exit 19; fi
        if [[ $PROBE_SCENARIO == malformed-list ]]; then printf '%s\0\n' "$identifier"; exit; fi
        if [[ -e $PROBE_STATE ]]; then printf '%s\n' "$identifier"; fi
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

        (shadow / "host/tools").mkdir(parents=True)
        (shadow / "host/tools/adapters").mkdir(parents=True)
        (shadow / "host/tools/validation/upstream").mkdir(parents=True)

        shutil.copyfile(ROOT / "host/tools/inference_native.sh", shadow / "host/tools/inference_native.sh")

        for name in (
            "container_operation.sh",
            "docker_client.sh",
            "image_lifecycle.sh",
            "adapters/docker_inspection.sh",
            "validation/upstream/container_ids.sh",
            "validation/upstream/container_state.sh",
        ):
            shutil.copyfile(ROOT / "host/tools" / name, shadow / "host/tools" / name)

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
        self.assertIn("acquisition retirement is unconfirmed", probe_process.stderr)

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

    def test_success_removes_owned_containers_before_temporary_inputs(self):
        probe_process = self.run_probe("success")

        self.assertEqual(0, probe_process.returncode, msg=probe_process.stderr)
        self.assertEqual(["create", "start", "ps", "rm", "ps"], (self.directory / "calls").read_text().splitlines())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def run_build(self, scenario: str) -> subprocess.CompletedProcess[str]:
        """Run the actual SDK adapter with an observable image-retirement port."""
        sdk_checkout = self.directory / "checkout"

        (sdk_checkout / "host/tools").mkdir(parents=True)
        (sdk_checkout / "host/tools/adapters").mkdir(parents=True)
        (sdk_checkout / "host/tools/validation/upstream").mkdir(parents=True)

        shutil.copyfile(ROOT / "host/tools/inference_native.sh", sdk_checkout / "host/tools/inference_native.sh")

        for relative_source in (
            "container_operation.sh",
            "docker_client.sh",
            "image_lifecycle.sh",
            "adapters/docker_inspection.sh",
            "validation/upstream/container_ids.sh",
            "validation/upstream/container_state.sh",
        ):
            shutil.copyfile(ROOT / "host/tools" / relative_source, sdk_checkout / "host/tools" / relative_source)

        (sdk_checkout / "operations/docker").mkdir(parents=True)

        shutil.copyfile(
            ROOT / "operations/docker/sdk_operation.sh",
            sdk_checkout / "operations/docker/sdk_operation.sh"
        )

        (sdk_checkout / "operations/docker/image_retirement.sh").write_text(
            '''set -eu
[[ $1 == --automatic ]]
[[ ! -e $PROBE_STATE ]]
readarray -t paths < "$PROBE_REPORT"
[[ ! -e ${paths[0]} && ! -e ${paths[1]} ]]
root=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec {borrow}< "$root"
flock --exclusive --nonblock "$borrow"
printf 'retired\\n' > "$PROBE_REPORT.retired"
'''
        )

        (build_command, build_environment) = self.invocation(scenario)
        build_command[-1] = str(sdk_checkout)

        build_command[2] = build_command[2].replace(
            'host/tools/container_operation.sh',
            'operations/docker/sdk_operation.sh'
        )

        build_command[2] = build_command[2].replace('operation_begin "$root"', 'sdk_operation_begin')

        build_command[2] = build_command[2].replace(
            'budget=10',
            (
                'image_retire_after_success=true\n'
                'operation_success=$\'build completed\\n\'\n'
                'if [[ $PROBE_SCENARIO == reporter-unknown ]]; then\n'
                '    operation_report() {\n'
                '        inference_retirement_confirmed=false\n'
                '        printf "false\\n" > "$PROBE_REPORT.reported"\n'
                '        return 17\n'
                '    }\n'
                'fi\n'
                'budget=10'
            ),
        )

        return subprocess.run(
            build_command,
            env=build_environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False
        )

    def test_successful_build_retires_images_only_after_cleanup_and_lock_release(self) -> None:
        completed_process = self.run_build("success")

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual("retired\n", pathlib.Path(self.environment["PROBE_REPORT"] + ".retired").read_text())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))

    def test_unconfirmed_reporter_cannot_start_automatic_image_retirement(self) -> None:
        """Settled build success survives reporting uncertainty without a new effect."""
        completed_process = self.run_build("reporter-unknown")

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual("false\n", pathlib.Path(self.environment["PROBE_REPORT"] + ".reported").read_text())
        self.assertFalse(pathlib.Path(self.environment["PROBE_REPORT"] + ".retired").exists())
        self.assertTrue(all(not owned_path.exists() for owned_path in self.owned_paths()))
        self.assertEqual(["create", "start", "ps", "rm", "ps"], (self.directory / "calls").read_text().splitlines())

        with checkout_image_lease(self.directory / "checkout", exclusive=True):
            pass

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

        with checkout_image_lease(consumer_root, exclusive=True):
            pass

    def test_false_success_removal_and_failed_enumeration_retain_inputs(self):
        for scenario in ("residue", "enumeration-failure", "malformed-list"):
            with self.subTest(scenario=scenario):
                probe_process = self.run_probe(scenario)

                self.assertEqual(2, probe_process.returncode, msg=probe_process.stderr)
                self.assertTrue(all(owned_path.is_dir() for owned_path in self.owned_paths()))
                self.assertIn("Retained operation", probe_process.stderr)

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

        for directory in (project, pool, bundle):
            directory.mkdir()

        for relative in (
            "container_operation.sh",
            "image_lifecycle.sh",
            "inference_native.sh",
            "work.py",
            "image_build.sh",
            "image_build.py",
            "adapters/docker_inspection.sh",
            "validation/upstream/container_ids.sh",
            "validation/upstream/container_state.sh",
        ):
            destination = bundle / "tools" / relative

            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "host/tools" / relative, destination)

        acquisition = bundle / "acquisition_tool"

        acquisition.mkdir()

        for name in ("__init__.py", "context.py"):
            shutil.copyfile(ROOT / "packages/acquisition/acquisition_tool" / name, acquisition / name)

        with (acquisition / "context.py").open("a") as adapter:
            adapter.write(r"""
def source_git(root, *arguments):
    return subprocess.check_output([
        sys.executable, os.environ['PROOF_ENGINE'], '--git',
        '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
        '-C', str(root), *arguments,
    ])
""")

        committed_sources = {
            "compose/images.yaml": "services: {provider: {build: {context: .}}}\n",
            "Dockerfile": "FROM scratch\n"
                "COPY payload.py /payload.py\n",
            "payload.py": 'VALUE = "committed"\n',
        }

        for (name, contents) in committed_sources.items():
            source = project / name

            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(contents)

        client_source = (ROOT / "host/tools/docker_client.sh").read_text()

        self.assertEqual(1, client_source.count("docker_client_prepare() {"))
        client_source = client_source.replace("docker_client_prepare() {", "fixture_client_prepare() {", 1)

        (bundle / "tools/docker_client.sh").write_text(
            client_source
            + r'''
docker_client_prepare() {
    fixture_client_prepare "$@" || return "$?"
    engine=("$PROOF_REAL_PYTHON" "$PROOF_ENGINE")
    printf '%s\n' "$docker_client_directory" >> "$PROOF_DIR/private-paths"
}
'''
        )

        (project / "pyproject.toml").write_text('[project]\n'
            'dependencies=[]\n')

        project_hash = hashlib.sha256((project / "pyproject.toml").read_bytes()).hexdigest()

        (project / "pylock.toml").write_text(json.dumps({"project-sha256": project_hash}))
        (pool / "wheelhouse.pyz").write_bytes(b"selected tool fixture")
        (pool / "fixture.whl").write_bytes(b"selected wheel bytes")
        (pool / "unselected.whl").write_bytes(b"not in the verified selection")

        (project / "tool.json").write_text(
            json.dumps(
                {
                    "name": "wheelhouse.pyz",
                    "sha256": hashlib.sha256((pool / "wheelhouse.pyz").read_bytes()).hexdigest(),
                }
            )
        )

        (project / "projection.py").write_text(r'''import json, pathlib, sys
sys.path.insert(0, __import__('os').environ['BUILD_SOURCE_TOOLS'])
from image_build import capture_inputs
from work import read_record, write_record
action, stage, profile, pool = sys.argv[1:]
stage, pool = pathlib.Path(stage), pathlib.Path(pool)
root = pathlib.Path(__file__).parent
if action == 'capture':
    pin = read_record(root / 'tool.json')
    capture_inputs(project_file=root / 'pyproject.toml', lock_file=root / 'pylock.toml', wheelhouse_archive=pool / pin['name'], tool_sha256=pin['sha256'], captured_inputs=stage)
elif action == 'target':
    selected = read_record(stage / 'target.json')['target'][profile]
    write_record(stage / 'bake.json', {'target': {profile: selected}})
    (stage / 'base.txt').write_text(selected['args']['PYTHON_BASE'] + '\n')
else:
    raise ValueError(action)
''')

        self.engine.write_text(r'''import hashlib, json, os, pathlib, sys, time
if sys.argv[1:2] == ['--git']:
    arguments = sys.argv[2:]
    expected = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-C', os.environ['PROOF_PROJECT']]
    if arguments[:6] != expected:
        raise SystemExit('Unexpected source Git command prefix')
    arguments = arguments[6:]
    sources = {name: contents.encode() for name, contents in json.loads(os.environ['PROOF_COMMITTED_SOURCE']).items()}
    blobs = {hashlib.sha1(b'blob ' + str(len(contents)).encode() + b'\0' + contents).hexdigest(): (name, contents) for name, contents in sources.items()}
    if arguments[:2] == ['cat-file', 'blob'] and len(arguments) == 3:
        sys.stdout.buffer.write(blobs[arguments[2]][1])
    elif arguments[0] == 'ls-tree':
        recursive, terminated = '-r' in arguments, '-z' in arguments
        position = arguments.index('--')
        if arguments[position - 1] != 'a' * 40:
            raise SystemExit('Unexpected source revision')
        selectors = arguments[position + 1:]
        if not selectors or any(name not in ('.', 'Dockerfile', 'Dockerfile.dockerignore', 'compose/images.yaml') for name in selectors):
            raise SystemExit('Unexpected source selector')
        if not recursive and selectors == ['.']:
            sys.stdout.buffer.write(b'040000 tree ' + b'd' * 40 + b'\t.\n')
        else:
            separator = b'\0' if terminated else b'\n'
            for object_id, (name, contents) in sorted(blobs.items(), key=lambda item: item[1][0]):
                if any(selector == '.' or selector == name or name.startswith(selector + '/') for selector in selectors):
                    sys.stdout.buffer.write(b'100644 blob ' + object_id.encode() + b'\t' + name.encode() + separator)
    else:
        raise SystemExit('Unexpected source Git operation')
    raise SystemExit(0)
p=pathlib.Path(os.environ['PROOF_DIR']); state=p/'containers';state.mkdir(exist_ok=True)
a=sys.argv[1:]
while a and a[0] in ('--config','--host'):
    if a[0]=='--config':
        with (p/'private-paths').open('a') as output: output.write(str(pathlib.Path(a[1]).parent)+'\n')
    a=a[2:]
with (p/'calls.jsonl').open('a') as f: f.write(json.dumps(a)+'\n')
if a[0]=='create':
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
    if '--requirements' in args: (stage/'scratch/install.txt').write_text('file:///wheels/fixture.whl --hash=sha256:'+result['artifact_entries'][0]['sha256']+'\n')
    print(json.dumps(result))
elif a[:2]==['buildx','bake']:
    if '--print' in a:
        print(json.dumps({'target':{a[-1]:{'args':{'PYTHON_BASE':'fixture-base'},'tags':['fixture:original'],'context':'.','dockerfile':'Dockerfile'}}}))
    else:
        (p/'bake.ready').touch()
        while not (p/'bake.release').exists(): time.sleep(.01)
        status=int(os.environ.get('PROOF_BAKE_STATUS','0'))
        if not status: pathlib.Path(a[a.index('--metadata-file')+1]).write_text(json.dumps({'provider':{'containerimage.digest':os.environ.get('PROOF_IDENTITY','sha256:'+'a'*64)}}))
        sys.exit(status)
elif a[0]=='info': print('["name=rootless"]')
elif a[:2]==['image','inspect']: print(os.environ.get('PROOF_OBSERVED_ID','sha256:'+'b'*64))
elif a[0]=='ps':
    for f in state.iterdir(): print(f.name)
elif a[0]=='rm':
    if os.environ.get('PROOF_HOLD_RM'):
        (p/'rm.ready').touch()
        while not (p/'rm.release').exists(): time.sleep(.01)
    for x in a[1:]:
        if not x.startswith('-'): (state/x).unlink()
else: raise SystemExit('unsupported fake engine call '+repr(a))
''')

        environment = self.environment | {
            "PROOF_POOL": str(pool),
            "PROOF_REAL_PYTHON": sys.executable,
            "PROOF_ENGINE": str(self.engine),
            "PROOF_PROJECT": str(project),
            "PROOF_COMMITTED_SOURCE": json.dumps(committed_sources),
            "BUILD_SOURCE_TOOLS": str(bundle / "tools"),
        }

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
python3() {
    if [[ -n ${PROOF_GATE_PUBLISH-} && ${4-} == "$BUILD_SOURCE_TOOLS/image_build.py" && ${5-} == publish ]]; then
        touch "$PROOF_DIR/publish.ready"
        while [[ ! -e $PROOF_DIR/publish.release ]]; do sleep 0.01; done
    fi
    "$PROOF_REAL_PYTHON" "$@"
}
export -f git python3
exec bash "$bundle/tools/image_build.sh" "$project" unix:///fixture.sock provider "$3" projection
''',
            "bash",
            str(project),
            str(bundle),
            str(pool),
        ]

        return (project, pool, environment, command)

    def transaction_case(self, fixture, name, **overrides):
        (project, pool, environment, command) = fixture
        evidence = self.directory / name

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
                for ready in ["bake.ready", "publish.ready"] if overrides.get("PROOF_GATE_PUBLISH") else []:
                    deadline = time.monotonic() + 15

                    while not (evidence / ready).exists():
                        self.assertIsNone(process.poll(), stderr.read_text())
                        self.assertLess(time.monotonic(), deadline, stderr.read_text())
                        time.sleep(0.01)

                    with self.assertRaises(RuntimeError):
                        with checkout_image_lease(project, exclusive=False):
                            self.fail("The transaction released its publication lease")

                    (evidence / ready.replace(".ready", ".release")).touch()

                if not overrides.get("PROOF_GATE_PUBLISH"):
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
            for name in set(private_paths.read_text().splitlines()):
                owned = pathlib.Path(name)

                self.assertEqual(pathlib.Path("/tmp"), owned.parent)
                self.assertTrue(owned.name.startswith(("nmr-provider-tools.", "nmrnet-docker-client.")))
                self.addCleanup(shutil.rmtree, owned, ignore_errors=True)

        runs = set((project / "tmp").glob("*_build*")) - prior_runs

        self.assertEqual(1, len(runs), stderr.read_text())
        run = runs.pop()
        calls_path = evidence / "calls.jsonl"
        calls = [json.loads(line) for line in calls_path.read_text().splitlines()] if calls_path.exists() else []

        return (status, run, calls, evidence)

    def test_fixed_build_keeps_one_lease_selected_bytes_and_original_image_tags(self):
        fixture = self.transaction_fixture()
        (project, pool, environment, command) = fixture
        busy = self.directory / "busy"

        busy.mkdir()

        with checkout_image_lease(project, exclusive=False):
            rejected = subprocess.run(
                command,
                env=environment | {"PROOF_DIR": str(busy)},
                capture_output=True,
                text=True,
                timeout=10
            )

        self.assertNotEqual(0, rejected.returncode)
        self.assertFalse((project / "tmp").exists())
        self.assertFalse((busy / "calls.jsonl").exists())
        (status, run, calls, evidence) = self.transaction_case(fixture, "success", PROOF_GATE_PUBLISH="1")

        self.assertEqual(0, status, (evidence / "stderr").read_text())
        self.assertFalse(run.name.endswith((".failed", ".in-progress")))
        published = json.loads((run / "images.json").read_text())

        self.assertEqual([{"tag": "fixture:original", "id": "sha256:" + "b" * 64}], published["images"])
        self.assertIn(["image", "inspect", "--format", "{{.Id}}", "sha256:" + "a" * 64], calls)
        workers = [call for call in calls if call[0] == "create"]

        self.assertEqual(2, len(workers))
        self.assertNotIn("--requirements", workers[0])
        self.assertIn("--requirements", workers[1])
        self.assertEqual({"fixture.whl"}, {path.name for path in (run / "inputs/wheels").iterdir()})
        self.assertEqual((pool / "fixture.whl").read_bytes(), (run / "inputs/wheels/fixture.whl").read_bytes())

        self.assertEqual(
            (project / "compose/images.yaml").read_bytes(),
            (run / "inputs/declaration/compose/images.yaml").read_bytes(),
        )

        captured_source = run / "inputs/source-capture/source"

        self.assertEqual(
            {"Dockerfile", "payload.py", "compose/images.yaml"},
            {
                item["path"]
                for item in json.loads((run / "inputs/sources.json").read_text())["contexts"]
            },
        )

        self.assertEqual((project / "payload.py").read_bytes(), (captured_source / "payload.py").read_bytes())
        invocation_source = run.with_name(run.name + ".in-progress") / "inputs/source-capture/source"

        self.assertEqual(
            str(invocation_source),
            json.loads((run / "inputs/bake.json").read_text())["target"]["provider"]["context"]
        )

        self.assertTrue((run / "inputs/scratch/install.txt").is_file())
        self.assertFalse(list((evidence / "containers").iterdir()))

    def test_fixed_build_capture_failures_settle_before_any_engine_dispatch(self):
        fixture = self.transaction_fixture()
        (project, pool, _environment, _command) = fixture
        lock = project / "pylock.toml"
        tool = pool / "wheelhouse.pyz"
        (original_lock, original_tool) = (lock.read_bytes(), tool.read_bytes())

        for kind in ("missing-lock", "stale-lock", "missing-tool", "corrupt-tool"):
            with self.subTest(kind=kind):
                lock.write_bytes(original_lock)
                tool.write_bytes(original_tool)

                if kind == "missing-lock":
                    lock.unlink()
                elif kind == "stale-lock":
                    lock.write_text('{"project-sha256":"changed"}')
                elif kind == "missing-tool":
                    tool.unlink()
                else:
                    tool.write_bytes(b"corrupt tool bytes")

                (status, run, calls, evidence) = self.transaction_case(fixture, kind)

                self.assertNotEqual(0, status)
                self.assertTrue(run.name.endswith(".failed"), (evidence / "stderr").read_text())
                self.assertEqual([], calls)
                self.assertEqual("failure", json.loads((run / "images.json").read_text())["outcome"])
                self.assertTrue((run / "inputs/pyproject.toml").exists())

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
