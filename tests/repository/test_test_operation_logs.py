"""Retain test output through the existing exact-container retirement owner."""

from tools.container_guard import require_container

require_container()

import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from hub.work import allocate_run, latest_output, publish_images
from tests.repository.fixtures.hub import issued_hub


class TestOperationLogsTests(unittest.TestCase):
    """Use real filesystem/native owners with only Git and Docker ports faked."""

    def setUp(self) -> None:
        self.fixture_directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout_root = self.fixture_directory / "checkout"

        self.checkout_root.mkdir()

        self.hub_environment = issued_hub(self, self.checkout_root)
        self.bundle_root = Path(self.hub_environment["HUB_RELEASE_ROOT"])

        self.engine_script = self.fixture_directory / "engine.sh"

        self.engine_script.write_text(r'''set -eu
printf '%s\n' "$*" >> "$PROBE_CALLS"
identifier=${@: -1}
case "$1" in
    create)
        [[ $2 == --label && $3 == org.nmr-provider-tools.operation=* ]] || exit 98
        owner=${3#org.nmr-provider-tools.operation=}
        sequence=1
        if [[ -f $PROBE_CALLS.sequence ]]; then read -r sequence < "$PROBE_CALLS.sequence"; fi
        printf -v identifier '%064x' "$sequence"
        printf '%s\n' "$((sequence + 1))" > "$PROBE_CALLS.sequence"
        shift
        while [[ $1 != --cidfile ]]; do shift; done
        printf '%s' "$identifier" > "$2"
        mkdir -p "$PROBE_STATE"
        printf 'true 0\n' > "$PROBE_STATE/$identifier"
        printf '%s\n' "$owner" > "$PROBE_STATE/$identifier.owner"
        if [[ $PROBE_SCENARIO == uncertain-create || $PROBE_SCENARIO == uncertain-retry ]]; then
            printf 'b%.0s' {1..64}; printf '\n'
            exit 7
        fi
        printf '%s\n' "$identifier" ;;
    start)
        prefix=worker
        if [[ $identifier == *2 ]]; then prefix='second worker'; fi
        printf '%s stdout\n' "$prefix"
        printf '%s stderr\n' "$prefix" >&2
        touch "$PROBE_STARTED"
        if [[ $PROBE_SCENARIO == cancel || $PROBE_SCENARIO == held-cleanup ]]; then sleep 20; fi
        status=0
        if [[ $PROBE_SCENARIO == worker-failure || $PROBE_SCENARIO == both-failures || $PROBE_SCENARIO == handled-failure || $PROBE_SCENARIO == swallowed-failure ]]; then status=23; fi
        printf 'false %s\n' "$status" > "$PROBE_STATE/$identifier"
        exit "$status" ;;
    inspect)
        [[ $2 == --format ]] || exit 98
        case "$3" in
            '{{.State.Running}} {{.State.ExitCode}}') cat "$PROBE_STATE/$identifier" ;;
            '{{index .Config.Labels "org.nmr-provider-tools.operation"}}') cat "$PROBE_STATE/$identifier.owner" ;;
            *) exit 98 ;;
        esac ;;
    kill) printf 'false 137\n' > "$PROBE_STATE/$identifier" ;;
    wait) printf '137\n' ;;
    logs)
        [[ -e $PROBE_STATE/$identifier ]] || exit 97
        if [[ $PROBE_SCENARIO == scaled-logs ]]; then head -c 20000000 /dev/zero; fi
        if [[ $PROBE_SCENARIO == aggregate-logs ]]; then
            if [[ $identifier == *1 ]]; then
                head -c 4194304 /dev/zero
                head -c 4194304 /dev/zero >&2
            else
                head -c 20000000 /dev/zero
            fi
        fi
        prefix=worker
        if [[ $identifier == *2 ]]; then prefix='second worker'; fi
        printf '%s stdout\n' "$prefix"
        printf '%s stderr\n' "$prefix" >&2
        [[ $PROBE_SCENARIO != log-failure && $PROBE_SCENARIO != both-failures ]] || exit 17 ;;
    ps)
        [[ ${@: -2:1} == --filter ]] || exit 98
        if [[ -d $PROBE_STATE ]]; then
            for state in "$PROBE_STATE"/*; do
                container_id=${state##*/}
                [[ $container_id =~ ^[0-9a-f]{64}$ ]] || continue
                case "$identifier" in
                    id=*) [[ $container_id == "${identifier#id=}" ]] || continue ;;
                    label=org.nmr-provider-tools.operation=*)
                        read -r owner < "$state.owner"
                        [[ $owner == "${identifier#label=org.nmr-provider-tools.operation=}" ]] || continue ;;
                    *) exit 98 ;;
                esac
                printf '%s\n' "$container_id"
            done
        fi ;;
    rm)
        if [[ $PROBE_SCENARIO == held-cleanup ]]; then
            touch "$PROBE_CLEANUP_STARTED"
            while [[ ! -e $PROBE_CLEANUP_RELEASE ]]; do sleep 0.01; done
        fi
        if [[ $PROBE_SCENARIO != cleanup-failure ]]; then
            rm "$PROBE_STATE/$identifier" "$PROBE_STATE/$identifier.owner"
            if [[ -z $(ls -A "$PROBE_STATE") ]]; then rmdir "$PROBE_STATE"; fi
        fi ;;
    *) exit 99 ;;
esac
''')

        self.environment = (
            os.environ
            | self.hub_environment
            | {
                "GIT_DIR": "/unreviewed-git-directory",
                "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/fixture.sock",
                "PROBE_ENGINE": str(self.engine_script),
                "PROBE_CALLS": str(self.fixture_directory / "calls"),
                "PROBE_STATE": str(self.fixture_directory / "state"),
                "PROBE_STARTED": str(self.fixture_directory / "started"),
                "PROBE_OPERATION": str(self.fixture_directory / "operation"),
                "PROBE_CLEANUP_STARTED": str(self.fixture_directory / "cleanup-started"),
                "PROBE_CLEANUP_RELEASE": str(self.fixture_directory / "cleanup-release"),
                "PROBE_REPORT_READY": str(self.fixture_directory / "report-ready"),
                "PROBE_REPORT_RELEASE": str(self.fixture_directory / "report-release"),
                "PROBE_REPORT_FACT": str(self.fixture_directory / "report-fact"),
            }
        )

    def command(self) -> list[str]:
        return [
            "bash",
            "-c",
            r'''set -euo pipefail
project=$1
bundle=$2
root=/an-unrelated-checkout-that-must-not-own-this-operation
# Git is an external port, not installed in this noexec-scratch checker.
git() {
    [[ $# == 5 && $1 == -C && $2 == "$project" && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    [[ ! -v GIT_DIR ]]
    printf 'a%.0s' {1..40}; printf '\n'
}
source "$bundle/tools/container_operation.sh"
if [[ -v PROBE_RECORD_OPERATION ]]; then
    operation_begin "$project" "$PROBE_RECORD_OPERATION" sdk-fixture
else
    operation_begin "$project" test sdk-fixture
fi
printf '%s\n' "$operation_directory" "$docker_client_directory" > "$PROBE_OPERATION"
engine=(bash "$PROBE_ENGINE")
if [[ $PROBE_SCENARIO == scaled-* ]]; then
    operation_engine_log_rotation_bytes=1048576
    operation_log_file_limit_bytes=2097152
    operation_log_limit_bytes=8388608
    operation_worker_limit=1
    operation_log_bytes_remaining=$operation_log_limit_bytes
fi
observed_finish() {
    local status=$1
    if operation_finish "$status"; then status=0; else status=$?; fi
    printf '%s\n' "$inference_retirement_confirmed" > "$PROBE_REPORT_FACT"
    printf '%s\n' "$operation_log_root" > "$PROBE_REPORT_FACT.logs"
    exit "$status"
}
if [[ $PROBE_SCENARIO == reporter-unknown ]]; then
    # Only the reporting port is faulted; work and cleanup use their real owners.
    operation_report() { inference_retirement_confirmed=false; return 17; }
    operation_success=$'operation completed\n'
    trap 'observed_finish "$?"' EXIT
fi
if [[ -n ${PROBE_BLOCK_REPORT-} ]]; then
    primary_status=0
    if operation_run untimed --network none fixture-image; then :; else primary_status=$?; fi
    operation_success=$'operation completed\n'
    if [[ $PROBE_SCENARIO == unknown-native-report ]]; then
        inference_retirement_confirmed=false
        inference_native() { printf 'forbidden\n' > "$PROBE_REPORT_FACT.native"; return 99; }
    fi
    trap 'observed_finish "$?"' EXIT
    touch "$PROBE_REPORT_READY"
    while [[ ! -e $PROBE_REPORT_RELEASE ]]; do sleep 0.01; done
    exit "$primary_status"
fi
if [[ $PROBE_SCENARIO == nested-worker ]]; then
    operation_reserve_acquisition_receipt
    controller_native 'nested worker' untimed stdio bash -eu -c '
        source "$1/tools/container_operation.sh"
        operation_begin_scope "$NMR_SELECTED_DOCKER_ENDPOINT" "$2"
        engine=(bash "$PROBE_ENGINE")
        operation_run untimed --network none fixture-image
    ' bash "$bundle" "$operation_acquisition_receipt"
    exit "$?"
fi
if [[ $PROBE_SCENARIO == pre-dispatch ]]; then exit 19; fi
if [[ $PROBE_SCENARIO == refused-log-directory || $PROBE_SCENARIO == swallowed-refusal ]]; then printf 'occupied\n' > "$operation_record_run/logs/worker-1"; fi
if [[ $PROBE_SCENARIO == swallowed-failure || $PROBE_SCENARIO == swallowed-refusal ]]; then
    if operation_run untimed --network none fixture-image; then exit 99; fi
    exit 0
fi
if [[ $PROBE_SCENARIO == two-workers || $PROBE_SCENARIO == aggregate-logs || $PROBE_SCENARIO == scaled-policy ]]; then operation_run untimed --network none fixture-image; fi
if [[ $PROBE_SCENARIO == handled-failure ]]; then
    if operation_run untimed --network none fixture-image; then exit 99; fi
fi
if [[ $PROBE_SCENARIO == uncertain-retry ]]; then
    if operation_run untimed --network none fixture-image; then exit 99; fi
fi
if operation_run untimed --network none fixture-image; then exit 0; else exit "$?"; fi
''',
            "bash",
            str(self.checkout_root),
            str(self.bundle_root),
        ]

    def outcome(
        self,
        lane_process_result: subprocess.CompletedProcess[str],
        *,
        require_report: bool = True,
        record_operation: str = "test",
    ) -> Path:
        test_runs = list((self.checkout_root / "tmp").glob(f"*_{record_operation}*"))

        self.assertEqual(1, len(test_runs), lane_process_result.stderr)
        test_run = test_runs[0]

        if require_report:
            self.assertIn(str(test_run), lane_process_result.stderr)

        # Only failed/unknown operation scratch survives production cleanup.
        for private_path in (self.fixture_directory / "operation").read_text().splitlines():
            self.addCleanup(shutil.rmtree, private_path, ignore_errors=True)

        return test_run

    def run_probe(
        self,
        engine_scenario: str,
        *,
        require_report: bool = True,
        record_operation: str | None = None
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        (self.fixture_directory / "calls.sequence").unlink(missing_ok=True)

        lane_process_result = subprocess.run(
            self.command(),
            env=self.environment
            | {"PROBE_SCENARIO": engine_scenario}
            | ({"PROBE_RECORD_OPERATION": record_operation} if record_operation is not None else {}),
            cwd=self.fixture_directory,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

        return (
            lane_process_result,
            self.outcome(
                lane_process_result,
                require_report=require_report,
                record_operation=record_operation or "test"
            ),
        )

    def blocked_report(
        self,
        *,
        engine_scenario: str,
        blocked_channel: str
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        (read_descriptor, write_descriptor) = os.pipe()

        with (
            os.fdopen(read_descriptor, "rb", buffering=0) as blocked_reader,
            os.fdopen(write_descriptor, "wb", buffering=0) as blocked_writer,
        ):
            pipe_capacity = fcntl.fcntl(blocked_writer.fileno(), fcntl.F_SETPIPE_SZ, 4096)
            stdout_target = blocked_writer if blocked_channel == "stdout" else subprocess.PIPE
            stderr_target = blocked_writer if blocked_channel == "stderr" else subprocess.PIPE

            with subprocess.Popen(
                self.command(),
                env=self.environment | {"PROBE_SCENARIO": engine_scenario, "PROBE_BLOCK_REPORT": blocked_channel},
                cwd=self.fixture_directory,
                stdout=stdout_target,
                stderr=stderr_target,
                text=True,
            ) as lane_process:
                try:
                    ready_deadline = time.monotonic() + 10

                    while not (self.fixture_directory / "report-ready").exists():
                        self.assertLess(time.monotonic(), ready_deadline)
                        self.assertIsNone(lane_process.poll())
                        time.sleep(0.01)

                    self.assertTrue((self.fixture_directory / "report-ready").exists())
                    error_stream = blocked_reader if blocked_channel == "stderr" else lane_process.stderr
                    output_stream = blocked_reader if blocked_channel == "stdout" else lane_process.stdout

                    self.assertTrue(select.select([error_stream], [], [], 3)[0])
                    initial_stderr = os.read(error_stream.fileno(), pipe_capacity).decode()

                    self.assertIn("Test record:", initial_stderr)
                    self.assertTrue(select.select([output_stream], [], [], 3)[0])
                    initial_stdout = os.read(output_stream.fileno(), pipe_capacity).decode()

                    self.assertIn("worker stdout", initial_stdout)
                    self.assertEqual(pipe_capacity, os.write(blocked_writer.fileno(), b"x" * pipe_capacity))
                    (self.fixture_directory / "report-release").touch()

                    # Deliberately keep this pipe unread until the owner exits.
                    lane_process.wait(timeout=15)

                    self.assertEqual(b"x" * pipe_capacity, os.read(blocked_reader.fileno(), pipe_capacity))
                finally:
                    (self.fixture_directory / "report-release").touch()

                    if lane_process.poll() is None:
                        lane_process.kill()
                        lane_process.wait(timeout=5)

                    for private_path in (self.fixture_directory / "operation").read_text().splitlines():
                        self.addCleanup(shutil.rmtree, private_path, ignore_errors=True)

        lane_process_result = subprocess.CompletedProcess(
            self.command(),
            lane_process.returncode,
            initial_stdout,
            initial_stderr
        )

        return (lane_process_result, self.outcome(lane_process_result, require_report=False))

    def test_release_build_does_not_shadow_a_provider_image_build(self) -> None:
        """The same engine and profile can select both a release receipt and an image."""

        image_request = {
            "engine": self.environment["NMR_SELECTED_DOCKER_ENDPOINT"],
            "profile": "sdk-fixture",
            "revision": "a" * 40,
            "dependencies": [],
        }

        image_run = allocate_run(self.checkout_root, "build", image_request, "images.json")
        iid_receipt = image_run / "inputs/builder.iid"

        iid_receipt.write_text("sha256:" + "b" * 64)
        publish_images(self.checkout_root, image_run, iid_receipt, [])

        (lane_result, release_run) = self.run_probe("success", record_operation="release-build")

        self.assertEqual(0, lane_result.returncode, lane_result.stderr)
        self.assertEqual("worker stdout\n", (release_run / "logs/worker-1/stdout.log").read_text())

        for (operation_name, expected_path) in (
            ("build", image_run.with_suffix("") / "images.json"),
            ("release-build", release_run / "result.json"),
        ):
            (selected_receipt, _) = latest_output(
                self.checkout_root,
                operation_name,
                image_request["engine"],
                "sdk-fixture"
            )

            self.assertEqual(expected_path, selected_receipt)

    def test_unread_cleanup_warning_does_not_pin_the_lease_or_settle_unknown_work(self) -> None:
        (lane_process_result, test_run) = self.blocked_report(
            engine_scenario="cleanup-failure",
            blocked_channel="stderr"
        )

        self.assertEqual(2, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".in-progress"))
        self.assertFalse((test_run / "result.json").exists())
        self.assertTrue((self.fixture_directory / "state").exists())

        for private_path in (self.fixture_directory / "operation").read_text().splitlines():
            self.assertTrue(Path(private_path).exists())

        checkout_descriptor = os.open(self.checkout_root, os.O_RDONLY | os.O_DIRECTORY)

        try:
            fcntl.flock(checkout_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(checkout_descriptor)

    def test_unread_success_record_preserves_the_completed_operation(self) -> None:
        (lane_process_result, test_run) = self.blocked_report(engine_scenario="success", blocked_channel="stderr")

        self.assertEqual(0, lane_process_result.returncode)
        self.assertFalse(test_run.name.endswith((".failed", ".in-progress")))
        self.assertEqual("success", json.loads((test_run / "result.json").read_text())["outcome"])
        self.assertFalse((self.fixture_directory / "state").exists())
        self.assertEqual("true\n", (self.fixture_directory / "report-fact").read_text())

    def test_unread_stdout_preserves_the_successful_operation(self) -> None:
        (lane_process_result, test_run) = self.blocked_report(engine_scenario="success", blocked_channel="stdout")

        self.assertEqual(0, lane_process_result.returncode)
        self.assertEqual("success", json.loads((test_run / "result.json").read_text())["outcome"])
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_unread_failure_report_keeps_the_original_worker_failure(self) -> None:
        (lane_process_result, test_run) = self.blocked_report(
            engine_scenario="worker-failure",
            blocked_channel="stderr"
        )

        self.assertEqual(23, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".failed"))
        self.assertEqual(23, json.loads((test_run / "result.json").read_text())["exit_status"])

    def test_reporter_cannot_replace_an_existing_unknown_retirement_fact(self) -> None:
        (lane_process_result, test_run) = self.blocked_report(
            engine_scenario="unknown-native-report",
            blocked_channel="stderr"
        )

        self.assertEqual(2, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".in-progress"))
        self.assertFalse((test_run / "result.json").exists())
        self.assertEqual("false\n", (self.fixture_directory / "report-fact").read_text())
        self.assertFalse((self.fixture_directory / "report-fact.native").exists())
        finalization_log = test_run / "logs/finalization.log"

        self.assertIn("Operation effects or resource retirement could not be confirmed.", finalization_log.read_text())
        self.assertEqual(0o600, finalization_log.stat().st_mode & 0o777)
        self.assertTrue((self.fixture_directory / "state").exists())

    def test_unconfirmed_reporter_preserves_the_already_completed_work(self) -> None:
        """A fault at the reporting port cannot rewrite or repeat settled work."""
        (lane_process_result, test_run) = self.run_probe("reporter-unknown", require_report=False)

        self.assertEqual(0, lane_process_result.returncode, lane_process_result.stderr)
        self.assertEqual("success", json.loads((test_run / "result.json").read_text())["outcome"])
        self.assertFalse(test_run.name.endswith((".failed", ".in-progress")))
        self.assertEqual("false\n", (self.fixture_directory / "report-fact").read_text())
        self.assertEqual(str(test_run / "logs") + "\n", (self.fixture_directory / "report-fact.logs").read_text())
        self.assertFalse((self.fixture_directory / "state").exists())

        engine_calls = [
            engine_call.split()[0]
            for engine_call in (self.fixture_directory / "calls").read_text().splitlines()
        ]

        self.assertEqual(1, engine_calls.count("create"))
        self.assertEqual(1, engine_calls.count("start"))

        for private_path in (self.fixture_directory / "operation").read_text().splitlines():
            self.assertFalse(Path(private_path).exists())

    def test_nested_scope_logs_survive_parent_publication(self) -> None:
        (lane_process_result, test_run) = self.run_probe("nested-worker")

        self.assertEqual(0, lane_process_result.returncode, lane_process_result.stderr)
        self.assertEqual("retired\n", (test_run / "logs/acquisition-0.retired").read_text())
        nested_logs = test_run / "logs/acquisition-0.retired.logs/worker-1"

        self.assertIn(f"Operation logs: {nested_logs.parent.relative_to(test_run)} ", lane_process_result.stderr)

        for channel in ("stdout", "stderr"):
            self.assertEqual(f"worker {channel}\n", (nested_logs / f"{channel}.log").read_text())

        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual([], test_result["workers"])
        self.assertFalse(test_result["logs_collected"])
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_success_retains_separate_private_logs_and_keeps_live_output(self) -> None:
        (lane_process_result, test_run) = self.run_probe("success")

        self.assertEqual(0, lane_process_result.returncode, lane_process_result.stderr)
        self.assertEqual("worker stdout\n", lane_process_result.stdout)
        self.assertIn("worker stderr\n", lane_process_result.stderr)
        self.assertFalse(test_run.name.endswith((".failed", ".in-progress")))

        for channel_name in ("stdout", "stderr"):
            log_path = test_run / "logs/worker-1" / f"{channel_name}.log"

            self.assertEqual(f"worker {channel_name}\n", log_path.read_text())
            self.assertEqual(0o600, log_path.stat().st_mode & 0o777)

        self.assertEqual(0o700, (test_run / "logs").stat().st_mode & 0o777)
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual("success", test_result["outcome"])
        self.assertTrue(test_result["logs_collected"])
        self.assertEqual(8388608, test_result["engine_log_rotation_bytes"])
        self.assertEqual(16777216, test_result["log_file_limit_bytes"])
        self.assertEqual(33554432, test_result["operation_log_limit_bytes"])
        self.assertEqual(0, test_result["workers"][0]["container_exit_status"])
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertIn("--log-driver json-file --log-opt max-size=8388608 --log-opt max-file=1", engine_calls[0])

        self.assertLess(
            next(
                call_index
                for (call_index, engine_call) in enumerate(engine_calls)
                if engine_call.startswith("logs ")
            ),
            next(
                call_index
                for (call_index, engine_call) in enumerate(engine_calls)
                if engine_call.startswith("rm ")
            ),
        )

        self.assertFalse((self.fixture_directory / "state").exists())

    def test_worker_failure_keeps_status_even_when_log_collection_also_fails(self) -> None:
        for (engine_scenario, record_operation) in (("worker-failure", "release-package"), ("both-failures", None)):
            with self.subTest(engine_scenario=engine_scenario):
                (lane_process_result, test_run) = self.run_probe(engine_scenario, record_operation=record_operation)

                self.assertEqual(23, lane_process_result.returncode, lane_process_result.stderr)
                self.assertTrue(test_run.name.endswith(".failed"))
                test_result = json.loads((test_run / "result.json").read_text())

                self.assertEqual(23, test_result["exit_status"])
                self.assertEqual(engine_scenario == "worker-failure", test_result["logs_collected"])
                self.assertEqual("worker stdout\n", (test_run / "logs/worker-1/stdout.log").read_text())
                shutil.rmtree(test_run)

    def test_log_failure_fails_success_without_claiming_unretired_resources(self) -> None:
        (lane_process_result, test_run) = self.run_probe("log-failure")

        self.assertEqual(17, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual(17, test_result["log_capture_status"])
        self.assertIn("worker-1 (status 17)", lane_process_result.stderr)
        self.assertFalse(test_result["logs_collected"])
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_host_log_write_limit_preserves_bounded_partial_output(self) -> None:
        (lane_process_result, test_run) = self.run_probe("scaled-logs")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertNotEqual(0, test_result["log_capture_status"])
        self.assertFalse(test_result["logs_collected"])
        self.assertEqual(2097152, test_result["log_file_limit_bytes"])
        self.assertEqual(test_result["log_file_limit_bytes"], (test_run / "logs/worker-1/stdout.log").stat().st_size)
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_one_policy_controls_worker_admission_engine_options_and_evidence(self) -> None:
        (lane_process_result, test_run) = self.run_probe("scaled-policy")

        self.assertNotEqual(0, lane_process_result.returncode)
        test_result = json.loads((test_run / "result.json").read_text())

        for (field, expected) in (
            ("engine_log_rotation_bytes", 1048576),
            ("log_file_limit_bytes", 2097152),
            ("operation_log_limit_bytes", 8388608),
            ("worker_limit", 1),
        ):
            self.assertEqual(expected, test_result[field])

        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertEqual(test_result["worker_limit"], sum(call.startswith("create ") for call in engine_calls))
        self.assertIn(f'--log-opt max-size={test_result["engine_log_rotation_bytes"]}', engine_calls[0])
        self.assertIn("8 MiB total worker-log limit", lane_process_result.stderr)
        self.assertIn("engine logs rotate at 1 MiB", lane_process_result.stderr)
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_pre_dispatch_refusal_publishes_failure_without_engine_calls(self) -> None:
        (lane_process_result, test_run) = self.run_probe("pre-dispatch")

        self.assertEqual(19, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertFalse(test_result["logs_collected"])
        self.assertFalse((self.fixture_directory / "calls").exists())

    def test_log_directory_refusal_is_known_failed_without_worker_creation(self) -> None:
        (lane_process_result, test_run) = self.run_probe("refused-log-directory")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".failed"))
        self.assertEqual([], json.loads((test_run / "result.json").read_text())["workers"])
        self.assertFalse((self.fixture_directory / "calls").exists())

    def test_later_worker_cannot_exceed_the_whole_lane_log_budget(self) -> None:
        (lane_process_result, test_run) = self.run_probe("aggregate-logs")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual(2, len(test_result["workers"]))
        self.assertTrue(test_result["workers"][0]["logs_collected"])
        self.assertFalse(test_result["workers"][1]["logs_collected"])
        retained_bytes = sum(private_log.stat().st_size for private_log in (test_run / "logs").glob("worker-*/*.log"))

        self.assertLessEqual(retained_bytes, test_result["operation_log_limit_bytes"])

    def test_unknown_create_keeps_unfinished_record(self) -> None:
        (lane_process_result, test_run) = self.run_probe("uncertain-create", record_operation="release-build")

        self.assertEqual(7, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".in-progress"))
        self.assertFalse((test_run / "result.json").exists())
        self.assertNotIn("logs ", (self.fixture_directory / "calls").read_text())

    def test_handled_uncertain_create_cannot_dispatch_another_worker(self) -> None:
        (lane_process_result, test_run) = self.run_probe("uncertain-retry")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".in-progress"))
        self.assertFalse((test_run / "result.json").exists())
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertEqual(1, sum(engine_call.startswith("create ") for engine_call in engine_calls))
        self.assertFalse(any(engine_call.startswith("logs ") for engine_call in engine_calls))

    def test_unremoved_worker_keeps_unfinished_record_and_captured_logs(self) -> None:
        (lane_process_result, test_run) = self.run_probe("cleanup-failure")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".in-progress"))
        self.assertFalse((test_run / "result.json").exists())
        self.assertEqual("worker stdout\n", (test_run / "logs/worker-1/stdout.log").read_text())
        self.assertTrue((self.fixture_directory / "state").exists())

    def test_sequential_workers_keep_distinct_output_and_ordered_results(self) -> None:
        (lane_process_result, test_run) = self.run_probe("two-workers")

        self.assertEqual(0, lane_process_result.returncode, lane_process_result.stderr)
        self.assertFalse(test_run.name.endswith((".failed", ".in-progress")))
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertEqual(2, sum(engine_call.startswith("create ") for engine_call in engine_calls))

        self.assertIn("worker stdout\n"
            "second worker stdout\n",
            lane_process_result.stdout)

        for (worker_number, output_prefix) in ((1, "worker"), (2, "second worker")):
            for output_channel in ("stdout", "stderr"):
                private_log = test_run / f"logs/worker-{worker_number}/{output_channel}.log"

                self.assertEqual(f"{output_prefix} {output_channel}\n", private_log.read_text())
                self.assertEqual(0o600, private_log.stat().st_mode & 0o777)

        worker_results = json.loads((test_run / "result.json").read_text())["workers"]

        self.assertEqual(
            [
                f"{worker_number:064x}"
                for worker_number in (1, 2)
            ],
            [
                worker_result["container_id"]
                for worker_result in worker_results
            ],
        )

        self.assertTrue(all(worker_result["logs_collected"] for worker_result in worker_results))
        self.assertEqual([0, 0], [worker_result["container_exit_status"] for worker_result in worker_results])

    def test_caller_cannot_turn_worker_failure_or_refusal_into_success(self) -> None:
        for engine_scenario in ("swallowed-failure", "swallowed-refusal"):
            with self.subTest(engine_scenario=engine_scenario):
                (lane_process_result, test_run) = self.run_probe(engine_scenario)

                self.assertNotEqual(0, lane_process_result.returncode)

                if engine_scenario == "swallowed-failure":
                    self.assertEqual(23, lane_process_result.returncode)

                self.assertTrue(test_run.name.endswith(".failed"))
                self.assertEqual("failure", json.loads((test_run / "result.json").read_text())["outcome"])
                shutil.rmtree(test_run)

    def test_handled_worker_failure_still_refuses_another_dispatch(self) -> None:
        (lane_process_result, test_run) = self.run_probe("handled-failure")

        self.assertEqual(23, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertEqual(1, sum(engine_call.startswith("create ") for engine_call in engine_calls))

    def test_cancellation_stops_then_captures_before_removal_and_keeps_143(self) -> None:
        with subprocess.Popen(
            self.command(),
            env=self.environment | {"PROBE_SCENARIO": "cancel"},
            cwd=self.fixture_directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as test_lane_process:
            startup_deadline = time.monotonic() + 10

            while not (self.fixture_directory / "started").exists() and (time.monotonic() < startup_deadline):
                if test_lane_process.poll() is not None:
                    break

                time.sleep(0.01)

            self.assertTrue((self.fixture_directory / "started").exists())
            os.kill(test_lane_process.pid, signal.SIGTERM)
            (stdout, stderr) = test_lane_process.communicate(timeout=15)

        lane_process_result = subprocess.CompletedProcess(self.command(), test_lane_process.returncode, stdout, stderr)
        test_run = self.outcome(lane_process_result)

        self.assertEqual(143, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual(143, test_result["exit_status"])
        self.assertTrue(test_result["logs_collected"])
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()
        engine_operations = [engine_call.split()[0] for engine_call in engine_calls]

        self.assertLess(engine_operations.index("kill"), engine_operations.index("logs"))
        self.assertLess(engine_operations.index("logs"), engine_operations.index("rm"))
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_repeated_signals_cannot_release_lease_or_publish_during_cleanup(self) -> None:
        with subprocess.Popen(
            self.command(),
            env=self.environment | {"PROBE_SCENARIO": "held-cleanup"},
            cwd=self.fixture_directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as test_lane_process:
            try:
                for marker_name in ("started", "cleanup-started"):
                    wait_deadline = time.monotonic() + 10

                    while not (self.fixture_directory / marker_name).exists() and (time.monotonic() < wait_deadline):
                        self.assertIsNone(test_lane_process.poll())
                        time.sleep(0.01)

                    self.assertTrue((self.fixture_directory / marker_name).exists())

                    if marker_name == "started":
                        os.kill(test_lane_process.pid, signal.SIGTERM)

                (unfinished_run,) = (self.checkout_root / "tmp").glob("*_test.in-progress")

                self.assertFalse((unfinished_run / "result.json").exists())
                self.assertEqual("worker stdout\n", (unfinished_run / "logs/worker-1/stdout.log").read_text())
                checkout_descriptor = os.open(self.checkout_root, os.O_RDONLY | os.O_DIRECTORY)

                try:
                    for repeated_signal in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                        os.kill(test_lane_process.pid, repeated_signal)

                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(checkout_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

                    self.assertIsNone(test_lane_process.poll())
                    self.assertFalse((unfinished_run / "result.json").exists())
                    (self.fixture_directory / "cleanup-release").touch()
                    (stdout, stderr) = test_lane_process.communicate(timeout=15)

                    fcntl.flock(checkout_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(checkout_descriptor)
            finally:
                (self.fixture_directory / "cleanup-release").touch()

                if test_lane_process.poll() is None:
                    test_lane_process.terminate()
                    test_lane_process.communicate(timeout=15)

        lane_process_result = subprocess.CompletedProcess(self.command(), test_lane_process.returncode, stdout, stderr)
        test_run = self.outcome(lane_process_result)

        self.assertEqual(143, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        self.assertTrue(json.loads((test_run / "result.json").read_text())["logs_collected"])
        self.assertFalse((self.fixture_directory / "state").exists())
