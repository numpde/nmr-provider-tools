"""Retain test output through the existing exact-container retirement owner."""

from tools.container_guard import require_container

require_container()

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.repository.quality.sources import ROOT


class TestOperationLogsTests(unittest.TestCase):
    """Use real filesystem/native owners with only Git and Docker ports faked."""

    def setUp(self) -> None:
        self.fixture_directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout_root = self.fixture_directory / "checkout"

        for source_relative in (
            "operations/docker/container_operation.sh",
            "operations/docker/docker_client.sh",
            "operations/docker/image_lifecycle.sh",
            "operations/docker/adapters/docker_inspection.sh",
            "operations/docker/validation/upstream/container_ids.sh",
            "operations/docker/validation/upstream/container_state.sh",
            "host/tools/inference_native.sh",
            "host/tools/work.py",
        ):
            captured_source = self.checkout_root / source_relative

            captured_source.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source_relative, captured_source)

        self.engine_script = self.fixture_directory / "engine.sh"

        self.engine_script.write_text(r'''set -eu
printf '%s\n' "$*" >> "$PROBE_CALLS"
identifier=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$1" in
    create)
        shift
        while [[ $1 != --cidfile ]]; do shift; done
        printf '%s' "$identifier" > "$2"
        printf 'true 0\n' > "$PROBE_STATE"
        printf '%s\n' "$identifier"
        [[ $PROBE_SCENARIO != uncertain-create && $PROBE_SCENARIO != uncertain-retry ]] || exit 7 ;;
    start)
        printf 'worker stdout\n'
        printf 'worker stderr\n' >&2
        touch "$PROBE_STARTED"
        if [[ $PROBE_SCENARIO == cancel ]]; then sleep 20; fi
        status=0
        if [[ $PROBE_SCENARIO == worker-failure || $PROBE_SCENARIO == both-failures ]]; then status=23; fi
        printf 'false %s\n' "$status" > "$PROBE_STATE"
        exit "$status" ;;
    inspect) cat "$PROBE_STATE" ;;
    kill) printf 'false 137\n' > "$PROBE_STATE" ;;
    wait) printf '137\n' ;;
    logs)
        [[ -e $PROBE_STATE ]] || exit 97
        if [[ $PROBE_SCENARIO == oversized-logs ]]; then head -c 20000000 /dev/zero; fi
        printf 'worker stdout\n'
        printf 'worker stderr\n' >&2
        [[ $PROBE_SCENARIO != log-failure && $PROBE_SCENARIO != both-failures ]] || exit 17 ;;
    ps) [[ ! -e $PROBE_STATE ]] || printf '%s\n' "$identifier" ;;
    rm) [[ $PROBE_SCENARIO == cleanup-failure ]] || rm "$PROBE_STATE" ;;
    *) exit 99 ;;
esac
''')

        self.environment = os.environ | {
            "GIT_DIR": "/unreviewed-git-directory",
            "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/fixture.sock",
            "PROBE_ENGINE": str(self.engine_script),
            "PROBE_CALLS": str(self.fixture_directory / "calls"),
            "PROBE_STATE": str(self.fixture_directory / "state"),
            "PROBE_STARTED": str(self.fixture_directory / "started"),
            "PROBE_OPERATION": str(self.fixture_directory / "operation"),
        }

    def command(self) -> list[str]:
        return [
            "bash",
            "-c",
            r'''set -euo pipefail
root=$1
# Git is an external port, not installed in this noexec-scratch checker.
git() {
    [[ $# == 5 && $1 == -C && $2 == "$root" && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    [[ ! -v GIT_DIR ]]
    printf 'a%.0s' {1..40}; printf '\n'
}
source "$root/operations/docker/container_operation.sh"
operation_begin sdk-fixture
printf '%s\n' "$operation_directory" "$docker_client_directory" > "$PROBE_OPERATION"
engine=(bash "$PROBE_ENGINE")
if [[ $PROBE_SCENARIO == pre-dispatch ]]; then exit 19; fi
if [[ $PROBE_SCENARIO == two-workers ]]; then operation_run untimed --network none fixture-image; fi
if [[ $PROBE_SCENARIO == uncertain-retry ]]; then
    if operation_run untimed --network none fixture-image; then exit 99; fi
fi
if operation_run untimed --network none fixture-image; then exit 0; else exit "$?"; fi
''',
            "bash",
            str(self.checkout_root),
        ]

    def outcome(self, lane_process_result: subprocess.CompletedProcess[str]) -> Path:
        test_runs = list((self.checkout_root / "tmp").glob("*_test*"))

        self.assertEqual(1, len(test_runs), lane_process_result.stderr)
        test_run = test_runs[0]

        self.assertIn(str(test_run), lane_process_result.stderr)

        # Only failed/unknown operation scratch survives production cleanup.
        for private_path in (self.fixture_directory / "operation").read_text().splitlines():
            self.addCleanup(shutil.rmtree, private_path, ignore_errors=True)

        return test_run

    def run_probe(self, engine_scenario: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        lane_process_result = subprocess.run(
            self.command(),
            env=self.environment | {"PROBE_SCENARIO": engine_scenario},
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

        return (lane_process_result, self.outcome(lane_process_result))

    def test_success_retains_separate_private_logs_and_keeps_live_output(self) -> None:
        (lane_process_result, test_run) = self.run_probe("success")

        self.assertEqual(0, lane_process_result.returncode, lane_process_result.stderr)
        self.assertIn("worker stdout\n", lane_process_result.stdout)
        self.assertIn("worker stderr\n", lane_process_result.stderr)
        self.assertFalse(test_run.name.endswith((".failed", ".in-progress")))

        for channel_name in ("stdout", "stderr"):
            log_path = test_run / "logs" / f"{channel_name}.log"

            self.assertEqual(f"worker {channel_name}\n", log_path.read_text())
            self.assertEqual(0o600, log_path.stat().st_mode & 0o777)

        self.assertEqual(0o700, (test_run / "logs").stat().st_mode & 0o777)
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual("success", test_result["outcome"])
        self.assertTrue(test_result["logs_collected"])
        self.assertEqual(8388608, test_result["engine_log_rotation_bytes"])
        self.assertEqual(16777216, test_result["log_file_limit_bytes"])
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
        for engine_scenario in ("worker-failure", "both-failures"):
            with self.subTest(engine_scenario=engine_scenario):
                (lane_process_result, test_run) = self.run_probe(engine_scenario)

                self.assertEqual(23, lane_process_result.returncode, lane_process_result.stderr)
                self.assertTrue(test_run.name.endswith(".failed"))
                test_result = json.loads((test_run / "result.json").read_text())

                self.assertEqual(23, test_result["exit_status"])
                self.assertEqual(engine_scenario == "worker-failure", test_result["logs_collected"])
                self.assertEqual("worker stdout\n", (test_run / "logs/stdout.log").read_text())
                shutil.rmtree(test_run)

    def test_log_failure_fails_success_without_claiming_unretired_resources(self) -> None:
        (lane_process_result, test_run) = self.run_probe("log-failure")

        self.assertEqual(17, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertEqual(17, test_result["log_capture_status"])
        self.assertFalse(test_result["logs_collected"])
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_host_log_write_limit_preserves_bounded_partial_output(self) -> None:
        (lane_process_result, test_run) = self.run_probe("oversized-logs")

        self.assertNotEqual(0, lane_process_result.returncode)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertNotEqual(0, test_result["log_capture_status"])
        self.assertFalse(test_result["logs_collected"])
        self.assertEqual(16777216, (test_run / "logs/stdout.log").stat().st_size)
        self.assertFalse((self.fixture_directory / "state").exists())

    def test_pre_dispatch_refusal_publishes_failure_without_engine_calls(self) -> None:
        (lane_process_result, test_run) = self.run_probe("pre-dispatch")

        self.assertEqual(19, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        test_result = json.loads((test_run / "result.json").read_text())

        self.assertFalse(test_result["logs_collected"])
        self.assertNotIn("create ", (self.fixture_directory / "calls").read_text())

    def test_unknown_create_keeps_unfinished_record(self) -> None:
        (lane_process_result, test_run) = self.run_probe("uncertain-create")

        self.assertNotEqual(lane_process_result.returncode, 0)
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
        self.assertEqual("worker stdout\n", (test_run / "logs/stdout.log").read_text())
        self.assertTrue((self.fixture_directory / "state").exists())

    def test_second_worker_is_refused_before_another_create(self) -> None:
        (lane_process_result, test_run) = self.run_probe("two-workers")

        self.assertEqual(2, lane_process_result.returncode, lane_process_result.stderr)
        self.assertTrue(test_run.name.endswith(".failed"))
        engine_calls = (self.fixture_directory / "calls").read_text().splitlines()

        self.assertEqual(1, sum(call.startswith("create ") for call in engine_calls))

    def test_cancellation_stops_then_captures_before_removal_and_keeps_143(self) -> None:
        with subprocess.Popen(
            self.command(),
            env=self.environment | {"PROBE_SCENARIO": "cancel"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as caller_process:
            startup_deadline = time.monotonic() + 10

            while not (self.fixture_directory / "started").exists() and (time.monotonic() < startup_deadline):
                if caller_process.poll() is not None:
                    break

                time.sleep(0.01)

            self.assertTrue((self.fixture_directory / "started").exists())
            os.kill(caller_process.pid, signal.SIGTERM)
            (stdout, stderr) = caller_process.communicate(timeout=15)

        lane_process_result = subprocess.CompletedProcess(self.command(), caller_process.returncode, stdout, stderr)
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
