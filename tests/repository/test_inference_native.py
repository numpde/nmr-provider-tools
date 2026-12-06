#!/usr/bin/env python3
"""Probe captured client ownership using finite offline process and file faults."""

from tools.container_guard import require_container

require_container()

import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import pathlib
from contextlib import suppress
from types import FrameType
from unittest.mock import patch


# Cover ten-second startup, twenty-second native work and retirement overhead.
# Tests of promptness and cancellation separately assert their narrower bounds.
# repo-check: allow-module-constant
NATIVE_FIXTURE_WATCHDOG_SECONDS = 35


class CapturedNativeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.helper = self.root / "inference_native.sh"

        self.helper.write_bytes(pathlib.Path("host/tools/inference_native.sh").read_bytes())
        self.bin = self.root / "bin"

        self.bin.mkdir()
        utility = pathlib.Path(__file__).resolve().parent / "fixtures/native_command.py"

        for name in ("mv", "head", "rm"):
            (self.bin / name).symlink_to(utility)

        self.observation = self.root / "client.json"
        self.control = self.root / "control.json"

        self.environment = os.environ | {
            "PATH": str(self.bin) + ":" + os.environ["PATH"],
            "PYTHONPATH": str(pathlib.Path.cwd()),
            "NATIVE_OBSERVATION": str(self.observation),
            "NATIVE_CONTROL": str(self.control),
            # Each probe owns its intended result; lost fixture wiring must
            # fail in the client rather than silently manufacture success.
            "NATIVE_STATUS": "0",
            # Behavior is an owned scenario input; ambient values cannot select
            # a stream or lifetime fault for an ordinary client.
            "NATIVE_BEHAVIOR": "",
            # Ordinary publication is owned here; only mv consumes this
            # selector, while rm/head keep their separate fault controls.
            "NATIVE_PUBLICATION_FAILURE": "",
            # Status receipt mutation is owned by the fixture and consumed
            # only when mv publishes status or head reads that status file.
            "NATIVE_STATUS_MUTATION": "",
        }

    def test_fault_commands_are_reached_through_shell_path(self):
        """The real utilities must never silently substitute for our injected ports."""
        pending = self.root / "status.pending"

        pending.write_text("123\n")
        receipt = self.root / "status.ready"

        moved = subprocess.run(
            ["bash", "-c", 'mv -- "$1" "$2"', "bash", str(pending), str(receipt)],
            env=self.environment | {"NATIVE_PUBLICATION_FAILURE": "ready"},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(29, moved.returncode, msg=moved.stderr)
        self.assertTrue(self.control.is_file())
        self.assertTrue(pending.exists())
        self.assertFalse(receipt.exists())

        status_file = self.root / "status"

        status_file.write_text("0\n")

        read = subprocess.run(
            ["bash", "-c", 'head -c 5 "$1"', "bash", str(status_file)],
            env=self.environment | {"NATIVE_STATUS_MUTATION": "read-error"},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(31, read.returncode, msg=read.stderr)
        self.assertEqual("", read.stdout)

        removed = subprocess.run(
            ["bash", "-c", 'rm -f -- "$1"', "bash", str(status_file)],
            env=self.environment | {"NATIVE_CLEANUP_FAILURE": "1"},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(23, removed.returncode, msg=removed.stderr)
        self.assertTrue(status_file.exists())

    def test_native_status_is_owned_at_construction_and_required_by_the_client(self):
        with patch.dict(os.environ, {"NATIVE_STATUS": "37"}):
            probe = CapturedNativeTests()

            probe.setUp()

            try:
                self.assertEqual("0", probe.environment["NATIVE_STATUS"])
                native_run = probe.run_native()

                self.assertEqual(0, native_run.returncode, msg=native_run.stderr)
                self.assertEqual("", native_run.stdout)
                self.assertEqual("", native_run.stderr)
                probe.assert_client_retired()
            finally:
                self.assertTrue(probe.doCleanups())

        environment = self.environment.copy()

        del environment["NATIVE_STATUS"]

        missing_status_run = subprocess.run(
            [sys.executable, str(pathlib.Path(__file__).resolve()), "native-client"],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(1, missing_status_run.returncode, msg=missing_status_run.stderr)
        self.assertIn("NATIVE_STATUS", missing_status_run.stderr)
        self.assertEqual("", missing_status_run.stdout)

    def test_control_failures_return_before_draining_full_public_stderr(self):
        # The harness consumes the returned fields privately. It proves that
        # callers can finish fact-permitted cleanup before publishing text.
        cases = (
            ("mktemp", "mktemp", 28, "true", "private evidence directory creation failed", "0", "discard"),
            ("mkfifo", "mkfifo", 29, "true", "private output setup failed", "0", "discard"),
            ("ready", "mv", 1, "false", "exact live identity", "0", "discard"),
            ("release", "mv", 29, "true", "parent release could not be published", "0", "discard"),
            ("status", "mv", 1, "true", "control publication failed", "0", "discard"),
            ("remove-success", "rm", 23, "true", "evidence directory removal", "0", "discard"),
            ("remove-failure", "rm", 7, "true", "control files", "7", "discard"),
            ("identity", "grep", 2, "true", "exactly one full immutable image ID", "0", "image-id"),
        )

        noise = 'printf "%s\\n" "$NATIVE_IO_PHASE" > "$NATIVE_IO_ENTERED"; head -c 65536 /dev/zero >&2; '

        for (phase, utility, expected_status, expected_fact, reason, native_status, result_mode) in cases:
            with self.subTest(phase=phase):
                entered = self.root / "io-entered"
                receipt = self.root / "io-return"
                diagnostic = self.root / "io-diagnostic"
                sentinel = self.root / "caller-sentinel"
                failed_anchor = self.root / "failed-anchor"

                for evidence_path in (entered, receipt, diagnostic, failed_anchor, self.observation):
                    evidence_path.unlink(missing_ok=True)

                sentinel.write_text("owned caller input\n")

                if utility == "mv":
                    body = (
                        '() { if [[ "${@: -1}" == */status."$NATIVE_IO_PHASE" '
                        '|| ( "$NATIVE_IO_PHASE" == status && "${@: -1}" == */status ) ]]; then '
                        'if [[ "$NATIVE_IO_PHASE" == ready ]]; then printf "%s\\n" "$BASHPID" > "$NATIVE_IO_ANCHOR"; fi; '
                        + noise
                        + 'return 29; fi; command mv "$@"; }'
                    )
                elif utility == "rm":
                    body = "() { " + noise + "return 23; }"
                else:
                    code = {"mktemp": 28, "mkfifo": 29, "grep": 31}[utility]
                    body = "() { " + noise + f"return {code}; }}"

                script = (
                    'source "$1"; inference_diagnostic=; '
                    "trap 'status=$?; trap - EXIT; "
                    'if "$inference_retirement_confirmed"; then /bin/rm -f -- "$NATIVE_IO_SENTINEL"; fi; '
                    'printf "%s %s %s\\n" "$status" "$inference_cancellation_status" "$inference_retirement_confirmed" > "$NATIVE_IO_RETURN"; '
                    'printf "%s" "$inference_diagnostic" > "$NATIVE_IO_DIAGNOSTIC"; exit "$status"\' EXIT; '
                    'if [[ "$NATIVE_IO_RESULT" == image-id ]]; then '
                    "inference_native probe untimed image-id bash -c 'printf \"sha256:%064d\\n\" 0'; "
                    'else inference_native probe untimed discard "$2" "$3" native-client; fi'
                )

                environment = self.environment | {
                    "NATIVE_STATUS": native_status,
                    "NATIVE_IO_PHASE": phase,
                    "NATIVE_IO_RESULT": result_mode,
                    "NATIVE_IO_ENTERED": str(entered),
                    "NATIVE_IO_RETURN": str(receipt),
                    "NATIVE_IO_DIAGNOSTIC": str(diagnostic),
                    "NATIVE_IO_SENTINEL": str(sentinel),
                    "NATIVE_IO_ANCHOR": str(failed_anchor),
                    f"BASH_FUNC_{utility}%%": body,
                }

                (read_descriptor, write_descriptor) = os.pipe()
                probe_process = None

                try:
                    os.set_blocking(write_descriptor, False)
                    prefill = b""

                    while True:
                        try:
                            count = os.write(write_descriptor, b"x" * 4096)
                            prefill += b"x" * count
                        except BlockingIOError:
                            break

                    os.set_blocking(write_descriptor, True)

                    probe_process = subprocess.Popen(
                        [
                            "/bin/bash",
                            "-euc",
                            script,
                            "bash",
                            str(self.helper),
                            sys.executable,
                            str(pathlib.Path(__file__).resolve()),
                        ],
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=write_descriptor,
                        start_new_session=True,
                    )

                    os.close(write_descriptor)
                    write_descriptor = None

                    self.assertEqual(expected_status, probe_process.wait(timeout=15))
                    self.assertEqual(phase + "\n", entered.read_text())
                    self.assertEqual(f"{expected_status} 0 {expected_fact}\n", receipt.read_text())
                    payload = diagnostic.read_text()

                    self.retain_cleanup(payload)
                    self.assertIn(reason, payload)
                    self.assertEqual(expected_fact == "false", sentinel.exists())

                    if failed_anchor.exists():
                        self.assert_retired(int(failed_anchor.read_text()))

                    if self.observation.exists():
                        self.assert_client_retired()

                    (stdout, _) = probe_process.communicate(timeout=3)

                    self.assertEqual(b"", stdout)
                    os.set_blocking(read_descriptor, False)
                    drained = b""

                    while True:
                        chunk = os.read(read_descriptor, 65536)

                        if not chunk:
                            break

                        drained += chunk

                    self.assertEqual(prefill, drained, msg="Control I/O wrote to public stderr before return")
                finally:
                    if write_descriptor is not None:
                        os.close(write_descriptor)

                    # Closing only the owned reader releases a failed finite
                    # fault probe; no unobserved process-group rescue is used.
                    os.close(read_descriptor)

                    if probe_process is not None:
                        probe_process.communicate(timeout=15)

    def test_captured_descriptor_setup_restores_following_stdio_and_caller_stderr(self):
        script = (
            'source "$1"; inference_native captured untimed discard bash -c \'printf "captured\\000\\377" >&2\'; '
            '[[ "$inference_retirement_confirmed" == true && -z "$inference_diagnostic" ]]; '
            "inference_native streaming untimed stdio bash -c 'printf \"stdio\\000\\377\\n\" >&2'; "
            '[[ "$inference_retirement_confirmed" == true && -z "$inference_diagnostic" ]]; '
            'printf "caller\\000\\376\\n" >&2'
        )

        completed_process = subprocess.run(
            ["/bin/bash", "-euc", script, "bash", str(self.helper)],
            # This stream test injects no file faults; use the real utilities.
            env=os.environ,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual(b"", completed_process.stdout)

        self.assertEqual(
            (b"stdio\0\xff\n"
                b"caller\0\xfe\n"),
            completed_process.stderr,
        )

    # silent-defaults: allow-contract -- Omitted result mode selects this fixture's captured discard profile; streaming scenarios select stdio explicitly; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_container_ordinary_signal_number_status_is_not_cancellation_or_expiry
    def container_policy_command(self, *, budget, mode="discard"):
        (command, environment) = self.command(budget=budget)

        command[2] = (
            'source "$1"; '
            "sleep() { "
            'if [[ "$#" == 1 && "$1" == 2 ]]; then '
            'printf "%s\\n" "$1" >> "$NATIVE_GRACE_CALLS"; '
            'if [[ -f "$scratch/status.deadline" && ! -L "$scratch/status.deadline" ]]; then '
            '/bin/cp -- "$scratch/status.deadline" "$NATIVE_DEADLINE_OBSERVED"; '
            'else printf absent > "$NATIVE_DEADLINE_ABSENT"; fi; fi; command sleep "$@"; }; '
            "trap 'status=$?; trap - EXIT; "
            'printf "%s %s %s\\n" "$status" "$inference_cancellation_status" "$inference_retirement_confirmed" > "$NATIVE_OUTCOME"; '
            'printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
            'container_native probe "$2" "$NATIVE_RESULT" "$3" "$4" native-client'
        )

        return (
            command,
            environment
            | {
                "NATIVE_RESULT": mode,
                "NATIVE_BEHAVIOR": "original-signals",
                "NATIVE_OUTCOME": str(self.root / "container-outcome"),
                "NATIVE_GRACE_CALLS": str(self.root / "container-grace"),
                "NATIVE_DEADLINE_OBSERVED": str(self.root / "container-deadline"),
                "NATIVE_DEADLINE_ABSENT": str(self.root / "container-no-deadline"),
                "NATIVE_SIGNAL_MARKER": str(self.root / "signal-observed"),
            },
        )

    def reset_container_observations(self):
        for name in (
            "client.json",
            "control.json",
            "container-handlers-ready",
            "signal-observed",
            "container-outcome",
            "container-grace",
            "container-deadline",
            "container-no-deadline",
        ):
            (self.root / name).unlink(missing_ok=True)

    def test_container_numeric_ten_second_expiry_uses_real_timeout_and_two_second_grace(self):
        (command, environment) = self.container_policy_command(budget="10")

        child_process = subprocess.Popen(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_file(self.root / "container-handlers-ready")
        observed = json.loads(self.observation.read_text())
        wrapper = pathlib.Path("/proc", str(observed["parent"]))
        timeout_pid = int((wrapper / "stat").read_text().rpartition(")")[2].split()[1])
        timeout_process = pathlib.Path("/proc", str(timeout_pid))
        arguments = (timeout_process / "cmdline").read_bytes().split(b"\0")[:-1]

        self.assertEqual([b"timeout", b"--foreground", b"--signal=USR2", b"--kill-after=2", b"10"], arguments[:5])
        executable = (timeout_process / "exe").resolve(strict=True)

        self.assertEqual(pathlib.Path("/usr/bin/timeout").resolve(), executable)
        version = subprocess.run([str(executable), "--version"], capture_output=True, text=True, check=True)

        self.assertIn("GNU coreutils", version.stdout.splitlines()[0])
        self.await_grace_sleep(child_process, seconds=2, wait_seconds=13)
        self.assertEqual(b"expired\n", (self.root / "container-deadline").read_bytes())
        self.assertTrue(pathlib.Path("/proc", str(observed["descendant"])).exists())
        self.await_file(self.root / "signal-observed")
        self.assertEqual("TERM\n", (self.root / "signal-observed").read_text())
        (stdout, stderr) = child_process.communicate(timeout=5)

        self.retain_cleanup(stderr)
        self.assertEqual(124, child_process.returncode, msg=stderr)
        self.assertEqual("", stdout)
        self.assertIn("deadline elapsed", stderr)
        self.assertEqual("124 0 true\n", (self.root / "container-outcome").read_text())
        self.assertEqual(["2"], (self.root / "container-grace").read_text().splitlines())
        self.assertFalse((self.root / "container-no-deadline").exists())
        self.assert_client_retired()

    def test_container_original_signals_reach_numeric_and_untimed_clients_without_expiry(self):
        for (budget, mode) in (("10", "discard"), ("untimed", "stdio")):
            for (signum, name) in ((signal.SIGHUP, "HUP"), (signal.SIGINT, "INT"), (signal.SIGTERM, "TERM")):
                with self.subTest(budget=budget, signal=signum):
                    self.reset_container_observations()
                    (command, environment) = self.container_policy_command(budget=budget, mode=mode)

                    child_process = subprocess.Popen(
                        command,
                        env=environment,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        start_new_session=True,
                    )

                    self.addCleanup(self.retire_probe, child_process)
                    self.await_file(self.root / "container-handlers-ready")
                    observed = json.loads(self.observation.read_text())

                    child_process.send_signal(signum)
                    self.await_grace_sleep(child_process, seconds=2)
                    self.assertTrue(pathlib.Path("/proc", str(observed["descendant"])).exists())
                    (stdout, stderr) = child_process.communicate(timeout=5)

                    self.retain_cleanup(stderr)
                    expected = 128 + signum

                    self.assertEqual(expected, child_process.returncode, msg=stderr)
                    self.assertEqual("", stdout)
                    self.assertEqual(name + "\n", (self.root / "signal-observed").read_text())
                    self.assertEqual(f"{expected} {expected} true\n", (self.root / "container-outcome").read_text())
                    self.assertEqual(["2"], (self.root / "container-grace").read_text().splitlines())
                    self.assertEqual(b"absent", (self.root / "container-no-deadline").read_bytes())
                    self.assertFalse((self.root / "container-deadline").exists())
                    self.assertNotIn("deadline elapsed", stderr)
                    self.assert_client_retired()

    def test_container_expiry_and_repeated_cancellation_never_renew_grace(self):
        original = self.helper.read_text()
        guard = "                        if [[ $cancelled == 0 ]]; then\n"

        self.assertEqual(1, original.count(guard))

        for phase in ("known-at-expiry", "during-expiry", "during-cancellation"):
            with self.subTest(phase=phase):
                self.reset_container_observations()
                self.helper.write_text(original)

                if phase == "known-at-expiry":
                    # A real signal at the exact validated-expiry guard keeps
                    # timeout and expired bytes real while fixing this ordering.
                    wait_for_term = (
                        "                        marker_deadline=$((SECONDS + 3))\n"
                        '                        while ! grep -Fxq TERM "$NATIVE_SIGNAL_MARKER" 2>/dev/null '
                        "&& (( SECONDS < marker_deadline )); do command sleep 0.01; done\n"
                        '                        if grep -Fxq TERM "$NATIVE_SIGNAL_MARKER" 2>/dev/null; '
                        'then kill -HUP "$BASHPID"; fi\n'
                    )

                    self.helper.write_text(original.replace(guard, wait_for_term + guard, 1))

                # silent-defaults: allow-contract -- The cancellation-only scenario is untimed; the two expiry scenarios receive a one-second client budget; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_container_expiry_and_repeated_cancellation_never_renew_grace
                budget = "untimed" if phase == "during-cancellation" else "1"

                (command, environment) = self.container_policy_command(budget=budget, mode="stdio")

                child_process = subprocess.Popen(
                    command,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )

                self.addCleanup(self.retire_probe, child_process)
                self.await_file(self.root / "container-handlers-ready")

                if phase == "during-cancellation":
                    child_process.send_signal(signal.SIGTERM)

                grace = self.await_grace_sleep(child_process, seconds=2, wait_seconds=5)

                if phase != "known-at-expiry":
                    child_process.send_signal(signal.SIGINT)

                (stdout, stderr) = child_process.communicate(timeout=5)

                self.retain_cleanup(stderr)

                # silent-defaults: allow-contract -- The known-expiry case injects HUP and expects 129; the other cases inject INT and expect 130; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_container_expiry_and_repeated_cancellation_never_renew_grace
                expected = 129 if phase == "known-at-expiry" else 130

                self.assertEqual(expected, child_process.returncode, msg=stderr)
                self.assertEqual("", stdout)
                self.assertEqual(f"{expected} {expected} true\n", (self.root / "container-outcome").read_text())
                self.assertEqual(["2"], (self.root / "container-grace").read_text().splitlines())
                markers = (self.root / "signal-observed").read_text().splitlines()

                if phase == "during-cancellation":
                    self.assertEqual(["TERM"], markers)
                    self.assertFalse((self.root / "container-deadline").exists())
                else:
                    self.assertEqual(b"expired\n", (self.root / "container-deadline").read_bytes())
                    self.assertIn("TERM", markers)

                    if phase == "known-at-expiry":
                        self.assertIn("HUP", markers)
                    # Once expiry grace has elapsed, forwarding is followed
                    # by KILL; a late handler is not promised another grace.

                self.assert_retired(grace)
                self.assert_client_retired()

        self.helper.write_text(original)

    def test_container_ordinary_signal_number_status_is_not_cancellation_or_expiry(self):
        for status in (129, 130, 143):
            with self.subTest(status=status):
                self.reset_container_observations()
                (command, environment) = self.container_policy_command(budget="10")

                completed_process = subprocess.run(
                    command,
                    env=environment | {"NATIVE_BEHAVIOR": "", "NATIVE_STATUS": str(status), "PATH": os.environ["PATH"]},
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )

                self.retain_cleanup(completed_process.stderr)
                self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("", completed_process.stdout)
                self.assertEqual(f"{status} 0 true\n", (self.root / "container-outcome").read_text())
                self.assertIn(f"native client exited with status {status}", completed_process.stderr)
                self.assertFalse((self.root / "container-grace").exists())
                self.assertFalse((self.root / "container-deadline").exists())
                self.assert_client_retired()

    # silent-defaults: allow-contract -- Direct captured-command probes use the declared twenty-second client budget unless a scenario supplies another policy; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_cleanup_preserves_primary_and_traps_are_restored
    def command(self, *, budget="20", environment=None):
        return (
            [
                "/bin/bash",
                "-euc",
                'source "$1"; inference_diagnostic=; '
                'trap \'status=$?; trap - EXIT; printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
                'inference_native probe "$2" discard "$3" "$4" native-client',
                "bash",
                str(self.helper),
                budget,
                sys.executable,
                str(pathlib.Path(__file__).resolve()),
            ],
            (self.environment if environment is None else environment),
        )

    # silent-defaults: allow-contract -- This runner forwards its declared twenty-second fixture budget unless the case explicitly selects another one; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_cleanup_preserves_primary_and_traps_are_restored
    def run_native(self, *, budget="20", additions=None):
        (command, environment) = self.command(budget=budget)

        # silent-defaults: allow-contract -- Omitted additions preserve the declared client scenario; supplied entries overlay only their selected inputs; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_cli_signal_dispositions_are_native
        completed_process = subprocess.run(
            command,
            env=environment | ({} if additions is None else additions),
            text=True,
            capture_output=True,
            timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS,
            check=False,
        )

        self.retain_cleanup(completed_process.stderr)

        return completed_process

    def retain_cleanup(self, stderr):
        for name in re.findall(r"/tmp/nmrnet-inference-native\.[A-Za-z0-9]+", stderr):
            self.addCleanup(subprocess.run, ["/bin/rm", "-rf", "--", name], check=True)

    def assert_retired(self, identifier):
        process_directory = pathlib.Path("/proc", str(identifier))
        deadline = time.monotonic() + 2

        while process_directory.exists() and (time.monotonic() < deadline):
            time.sleep(0.01)

        self.assertFalse(process_directory.exists(), msg=f"owned fixture process {identifier} remained")

    def assert_client_retired(self):
        observed = json.loads(self.observation.read_text())

        self.assert_retired(observed["pid"])

        if "descendant" in observed:
            self.assert_retired(observed["descendant"])

    def fact_command(self, *, budget, additions=None):
        (command, environment) = self.command(budget=budget)

        command[2] = (
            'source "$1"; inference_diagnostic=; inference_retirement_confirmed=false; '
            'trap \'status=$?; trap - EXIT; printf "%s\\n" "$inference_retirement_confirmed" > "$NATIVE_FACT"; '
            'printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
            'if inference_native probe "$2" discard "$3" "$4" native-client; then status=0; else status=$?; fi; exit "$status"'
        )

        environment = environment | {"NATIVE_FACT": str(self.root / "retired")}

        if additions is not None:
            environment |= additions

        return (command, environment)

    def run_fact(self, *, budget, additions=None):
        (command, environment) = self.fact_command(budget=budget, additions=additions)

        completed_process = subprocess.run(
            command,
            env=environment,
            text=True,
            capture_output=True,
            timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS,
            check=False,
        )

        self.retain_cleanup(completed_process.stderr)

        return (completed_process, (self.root / "retired").read_text().strip())

    def outcome_command(self, result, *, next_success):
        (command, environment) = self.command(budget="untimed")

        command[2] = (
            'source "$1"; inference_cancellation_status=777; '
            'if inference_native probe "$2" "$NATIVE_RESULT" "$3" "$4" native-client; then primary=0; else primary=$?; fi; '
            'printf "%s %s %s\\n" "$primary" "$inference_cancellation_status" "$inference_retirement_confirmed" > "$NATIVE_OUTCOME"; '
            'printf "%s" "$inference_diagnostic" >&2; '
            'if [[ "$NATIVE_NEXT" == yes ]]; then '
            'inference_native next untimed "$NATIVE_RESULT" true; '
            'printf "%s %s %s\\n" "$?" "$inference_cancellation_status" "$inference_retirement_confirmed" >> "$NATIVE_OUTCOME"; '
            'fi; exit "$primary"'
        )

        # silent-defaults: allow-contract -- The required next_success scenario selects whether a second successful native call exercises per-invocation reset; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_actual_signal_outcome_and_next_success_reset_are_per_invocation
        return (
            command,
            environment
            | {
                "NATIVE_RESULT": result,
                "NATIVE_NEXT": "yes" if next_success else "no",
                "NATIVE_OUTCOME": str(self.root / "outcome"),
            },
        )

    def test_ordinary_signal_number_status_has_no_actual_cancellation_outcome(self):
        for mode in ("discard", "stdio"):
            for status in (129, 130, 143):
                with self.subTest(mode=mode, status=status):
                    (command, environment) = self.outcome_command(mode, next_success=False)

                    completed_process = subprocess.run(
                        command,
                        env=environment | {"NATIVE_STATUS": str(status)},
                        capture_output=True,
                        text=True,
                        timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS,
                        check=False,
                    )

                    self.retain_cleanup(completed_process.stderr)
                    self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr)
                    self.assertEqual([f"{status} 0 true"], (self.root / "outcome").read_text().splitlines())

                    if mode == "discard":
                        self.assertIn(f"native client exited with status {status}", completed_process.stderr)

                    self.assert_client_retired()

    def await_term_handler(self):
        self.await_file(self.observation)
        observed = json.loads(self.observation.read_text())
        status = pathlib.Path("/proc", str(observed["pid"]), "status")
        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            fields = dict(line.split(":", 1) for line in status.read_text().splitlines() if ":" in line)

            if int(fields["SigCgt"].strip(), 16) & (1 << (signal.SIGTERM - 1)):
                return observed

            time.sleep(0.01)

        raise self.failureException("The actual native client did not install its TERM handler.")

    # silent-defaults: allow-contract -- Observe the actual one-second untimed grace within a three-second fixture window; container-grace cases supply their own bounds; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_second_signal_during_untimed_grace_updates_final_cancellation
    def await_grace_sleep(self, process, *, seconds=1, wait_seconds=3):
        children = pathlib.Path("/proc", str(process.pid), "task", str(process.pid), "children")
        deadline = time.monotonic() + wait_seconds

        while time.monotonic() < deadline:
            self.assertIsNone(process.poll(), msg="The owner exited before its grace phase was observed.")

            for identifier in children.read_text().split():
                child = pathlib.Path("/proc", identifier)

                try:
                    arguments = (child / "cmdline").read_bytes().split(b"\0")
                    waiting = (child / "wchan").read_text().strip()
                except (FileNotFoundError, ProcessLookupError):
                    continue

                if (
                    (arguments == [b"sleep", str(seconds).encode(), b""]) and
                    (
                        waiting in {"hrtimer_nanosleep", "do_nanosleep"}
                    )
                ):
                    return int(identifier)

            time.sleep(0.01)

        raise self.failureException(f"The actual owner did not enter its {seconds}-second grace sleep.")

    def test_untimed_cancellation_offers_term_before_retiring_resistant_descendant(self):
        for mode in ("discard", "stdio"):
            with self.subTest(mode=mode):
                self.observation.unlink(missing_ok=True)
                marker = self.root / "term-observed"

                marker.unlink(missing_ok=True)
                (command, environment) = self.outcome_command(mode, next_success=False)

                child_process = subprocess.Popen(
                    command,
                    env=environment | {"NATIVE_BEHAVIOR": "resistant"},
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )

                self.addCleanup(self.retire_probe, child_process)
                self.await_term_handler()
                child_process.send_signal(signal.SIGTERM)
                (stdout, stderr) = child_process.communicate(timeout=4)

                self.retain_cleanup(stderr)
                self.assertEqual(143, child_process.returncode, msg=stderr)
                self.assertEqual("", stdout)
                self.assertEqual("TERM\n", marker.read_text())
                self.assertEqual(["143 143 true"], (self.root / "outcome").read_text().splitlines())
                self.assert_client_retired()

    def test_numeric_cancellation_does_not_forward_term_or_invent_expiry(self):
        (command, environment) = self.outcome_command("discard", next_success=False)

        self.assertEqual("untimed", command[5])
        command[5] = "20"

        child_process = subprocess.Popen(
            command,
            env=environment | {"NATIVE_BEHAVIOR": "resistant"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_term_handler()
        child_process.send_signal(signal.SIGTERM)
        (stdout, stderr) = child_process.communicate(timeout=4)

        self.retain_cleanup(stderr)
        self.assertEqual(143, child_process.returncode, msg=stderr)
        self.assertEqual("", stdout)
        self.assertFalse((self.root / "term-observed").exists())
        self.assertNotIn("deadline elapsed", stderr)
        self.assertEqual(["143 143 true"], (self.root / "outcome").read_text().splitlines())
        self.assert_client_retired()

    def test_second_signal_during_untimed_grace_updates_final_cancellation(self):
        (command, environment) = self.outcome_command("stdio", next_success=False)

        child_process = subprocess.Popen(
            command,
            env=environment | {"NATIVE_BEHAVIOR": "resistant"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_term_handler()
        child_process.send_signal(signal.SIGTERM)
        self.await_file(self.root / "term-observed")
        grace = self.await_grace_sleep(child_process)
        anchor = json.loads(self.control.read_text())["anchor"]

        self.assertTrue(pathlib.Path("/proc", str(anchor)).exists())
        child_process.send_signal(signal.SIGINT)
        (stdout, stderr) = child_process.communicate(timeout=4)

        self.retain_cleanup(stderr)
        self.assertEqual(130, child_process.returncode, msg=stderr)
        self.assertEqual("", stdout)
        self.assertEqual(["130 130 true"], (self.root / "outcome").read_text().splitlines())
        self.assertEqual("TERM\n", (self.root / "term-observed").read_text())
        self.assert_retired(grace)
        self.assert_retired(anchor)
        self.assert_client_retired()

    def test_actual_signal_outcome_and_next_success_reset_are_per_invocation(self):
        for mode in ("discard", "stdio"):
            for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                with self.subTest(mode=mode, signum=signum):
                    self.observation.unlink(missing_ok=True)
                    (command, environment) = self.outcome_command(mode, next_success=True)

                    child_process = subprocess.Popen(
                        command,
                        env=environment | {"NATIVE_BEHAVIOR": "resistant", "PATH": os.environ["PATH"]},
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        start_new_session=True,
                    )

                    self.addCleanup(self.retire_probe, child_process)
                    self.await_file(self.observation)
                    child_process.send_signal(signum)
                    (_, stderr) = child_process.communicate(timeout=5)

                    self.retain_cleanup(stderr)
                    status = 128 + signum

                    self.assertEqual(status, child_process.returncode, msg=stderr)

                    self.assertEqual(
                        [f"{status} {status} true", "0 0 true"],
                        (self.root / "outcome").read_text().splitlines()
                    )

                    self.assert_client_retired()

    def test_early_known_and_unknown_failures_reset_outcome_without_dispatch(self):
        source = self.helper.read_text()
        creation = "scratch=$(umask 077; mktemp -d /tmp/nmrnet-inference-native.XXXXXXXX 2>/dev/null)"

        self.assertEqual(1, source.count(creation))

        for mode in ("discard", "stdio"):
            for (early, status, fact) in ((True, 28, "true"), (False, 1, "false")):
                with self.subTest(mode=mode, early=early):
                    self.helper.write_text(source.replace(creation, "scratch=$(exit 28)", 1) if early else source)
                    (command, environment) = self.outcome_command(mode, next_success=False)

                    # silent-defaults: allow-contract -- Scratch creation failure needs no publication fault; the post-creation case fails ready publication before native dispatch; proof=tests/repository/test_inference_native.py::CapturedNativeTests.test_early_known_and_unknown_failures_reset_outcome_without_dispatch
                    additions = {} if early else {"NATIVE_PUBLICATION_FAILURE": "ready"}

                    completed_process = subprocess.run(
                        command,
                        env=environment | additions,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False
                    )

                    self.retain_cleanup(completed_process.stderr)
                    self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr)
                    self.assertEqual([f"{status} 0 {fact}"], (self.root / "outcome").read_text().splitlines())
                    self.assertFalse(self.observation.exists())

                    if not early:
                        self.assert_retired(json.loads(self.control.read_text())["anchor"])

    def test_final_snapshot_reconciles_signal_after_existing_status_reconciliation(self):
        source = self.helper.read_text()
        boundary = "    trap - HUP INT TERM USR1\n"

        self.assertEqual(1, source.count(boundary))

        for mode in ("discard", "stdio"):
            for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                with self.subTest(mode=mode, signum=signum):
                    # Inject at the unique copy boundary; this does not claim
                    # to observe the external scheduler's tiny signal window.
                    self.helper.write_text(
                        source.replace(boundary, f'    kill -{int(signum)} "$BASHPID"\n' + boundary, 1)
                    )

                    (command, environment) = self.outcome_command(mode, next_success=False)

                    completed_process = subprocess.run(
                        command,
                        env=environment | {"PATH": os.environ["PATH"]},
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )

                    self.retain_cleanup(completed_process.stderr)
                    status = 128 + signum

                    self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr)
                    self.assertEqual([f"{status} {status} true"], (self.root / "outcome").read_text().splitlines())
                    self.assert_client_retired()

    def test_untimed_completion_preserves_status_and_has_no_short_operation_deadline(self):
        (completed_process, fact) = self.run_fact(budget="0.2", additions={"NATIVE_BEHAVIOR": "slow-success"})

        self.assertEqual(124, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual("true", fact)

        for status in (0, 7, 137):
            with self.subTest(status=status):
                (completed_process, fact) = self.run_fact(
                    budget="untimed",
                    additions={"NATIVE_BEHAVIOR": "slow-success", "NATIVE_STATUS": str(status)}
                )

                self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("true", fact)
                self.assertNotIn("deadline elapsed", completed_process.stderr)
                self.assert_client_retired()

    def test_untimed_output_eof_and_held_descendant_retire_before_fact_is_true(self):
        for behavior in ("closed-output", "held-descendant"):
            with self.subTest(behavior=behavior):
                (completed_process, fact) = self.run_fact(
                    budget="untimed",
                    additions={"NATIVE_BEHAVIOR": behavior, "NATIVE_STATUS": "7"}
                )

                self.assertEqual(7, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("true", fact)
                self.assertEqual("", completed_process.stdout)
                self.assert_client_retired()

    def test_untimed_cancellation_preserves_signals_and_confirms_retirement(self):
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                self.observation.unlink(missing_ok=True)
                (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_BEHAVIOR": "resistant"})

                child_process = subprocess.Popen(
                    command,
                    env=environment,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )

                self.addCleanup(self.retire_probe, child_process)
                self.await_file(self.observation)
                child_process.send_signal(signum)
                (stdout, stderr) = child_process.communicate(timeout=4)

                self.retain_cleanup(stderr)
                self.assertEqual(128 + signum, child_process.returncode, msg=stderr)
                self.assertEqual("true\n", (self.root / "retired").read_text())
                self.assertEqual("", stdout)
                self.assert_client_retired()

    def test_retirement_fact_is_false_during_the_birth_handoff(self):
        source = self.helper.read_text()

        birth = (
            "        (\n"
            "            exec {capture_guard}>&-\n"
            "            umask 077\n"
        )

        self.assertEqual(1, source.count(birth))
        sample = '            printf "%s\\n" "$inference_retirement_confirmed" "$BASHPID" > "$NATIVE_BIRTH_FACT"\n'
        source = source.replace(birth, "        (\n" + sample + birth[len("        (\n") :], 1)
        capture = "    drain=$!\n"

        self.assertEqual(1, source.count(capture))
        receipt = self.root / "birth-fact"

        self.helper.write_text(source.replace(capture, "    sleep 0.25\n" + capture, 1))
        (completed_process, fact) = self.run_fact(budget="untimed", additions={"NATIVE_BIRTH_FACT": str(receipt)})

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        (sampled, child) = receipt.read_text().splitlines()

        self.assertEqual("false", sampled)
        self.assert_retired(int(child))
        self.assertEqual("true", fact)

    def test_admitted_anchor_loss_retains_caller_resource_and_stops(self):
        drain_receipt = self.root / "drain"
        sentinel = self.root / "caller-resource"

        sentinel.write_text("still owned")
        source = self.helper.read_text()
        capture = "    drain=$!\n"

        self.assertEqual(1, source.count(capture))
        self.helper.write_text(source.replace(capture, capture + '    printf "%s\\n" "$drain" > "$NATIVE_DRAIN"\n', 1))
        (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_BEHAVIOR": "resistant"})

        command[2] = (
            'source "$1"; inference_diagnostic=; inference_retirement_confirmed=false; '
            'trap \'status=$?; trap - EXIT; if "$inference_retirement_confirmed"; then /bin/rm -f "$NATIVE_SENTINEL"; fi; '
            'printf "%s\\n" "$inference_retirement_confirmed" > "$NATIVE_FACT"; '
            'printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
            'if inference_native uncertain "$2" discard "$3" "$4" native-client; then status=0; else status=$?; fi; '
            'if ! "$inference_retirement_confirmed"; then exit "$status"; fi; '
            'printf forbidden > "$NATIVE_SUBSEQUENT"; inference_native forbidden 5 discard true'
        )

        child_process = subprocess.Popen(
            command,
            env=environment
            | {
                "NATIVE_DRAIN": str(drain_receipt),
                "NATIVE_SENTINEL": str(sentinel),
                "NATIVE_SUBSEQUENT": str(self.root / "next"),
            },
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_file(self.observation)
        observed = json.loads(self.observation.read_text())
        drain = int(drain_receipt.read_text())

        # These finite fixture processes remain recorded after their anchor dies.
        # Cleanup uses only those exact observations, after collecting primary status.
        os.kill(observed["parent"], signal.SIGKILL)

        try:
            (stdout, stderr) = child_process.communicate(timeout=4)

            self.retain_cleanup(stderr)
            self.assertEqual(1, child_process.returncode, msg=stderr)
            self.assertEqual("", stdout)
            self.assertEqual("false\n", (self.root / "retired").read_text())
            self.assertTrue(sentinel.exists())
            self.assertFalse((self.root / "next").exists())
            self.assertIn("Cannot confirm native client retirement", stderr)
            self.assertTrue(pathlib.Path("/proc", str(observed["descendant"])).exists())
        finally:
            for identifier in (observed["pid"], observed["descendant"], drain):
                self.kill_recorded_fixture(identifier)

    def kill_recorded_fixture(self, identifier):
        with suppress(ProcessLookupError):
            os.kill(identifier, signal.SIGKILL)

        self.assert_retired(identifier)

    def test_caller_cleanup_reads_confirmed_fact_at_return_signal_handoff(self):
        source = self.helper.read_text()

        handoff = (
            '    if "$monitor_enabled"; then set -m; fi\n'
            "    inference_cancellation_status=$cancelled\n"
            "    if [[ $inference_cancellation_status != 0 ]]; then status=$inference_cancellation_status; fi\n"
            '    return "$status"\n'
        )

        self.assertEqual(1, source.count(handoff))

        for (signum, expected) in ((None, 7), (signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=signum):
                sentinel = self.root / "caller-resource"

                sentinel.write_text("owned")
                self.helper.write_text(source)

                if signum is not None:
                    self.helper.write_text(
                        source.replace(handoff, f'    kill -{signum.value} "$BASHPID"\n' + handoff, 1)
                    )

                (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_STATUS": "7"})

                command[2] = (
                    'source "$1"; inference_diagnostic=; inference_retirement_confirmed=false; '
                    'trap \'status=$?; trap - EXIT; if "$inference_retirement_confirmed"; then /bin/rm -f "$NATIVE_SENTINEL"; fi; '
                    'printf "%s\\n" "$inference_retirement_confirmed" > "$NATIVE_FACT"; '
                    'printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
                    "trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM; "
                    'if inference_native probe "$2" discard "$3" "$4" native-client; then status=0; else status=$?; fi; exit "$status"'
                )

                completed_process = subprocess.run(
                    command,
                    env=environment | {"NATIVE_SENTINEL": str(sentinel)},
                    text=True,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )

                self.retain_cleanup(completed_process.stderr)
                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("true\n", (self.root / "retired").read_text())
                self.assertFalse(sentinel.exists())
                self.assert_client_retired()

    def test_anchor_join_interruption_retries_before_confirming_retirement(self):
        source = self.helper.read_text()
        retirement = 'kill -KILL -- "-$leader"'
        birth = '    leader=$!\n'
        join = '            wait "$leader" 2>/dev/null || :\n'

        self.assertEqual(1, source.count(retirement))
        self.assertEqual(1, source.count(birth))
        self.assertEqual(1, source.count(join))

        # TERM leaves the held anchor live so its actual wait can be interrupted.
        # Record that exact group before startup so failed assertions can retire
        # it before the next signal scenario starts.
        source = source.replace(retirement, 'kill -TERM -- "-$leader"', 1)

        source = source.replace(
            birth,
            birth + '    printf "%s\\n" "$leader" > "$NATIVE_ANCHOR"\n',
            1,
        )

        source = source.replace(
            join,
            '            printf "%s %s\\n" "$interrupt_count" "$inference_retirement_confirmed" >> "$NATIVE_JOIN"\n'
            + join,
            1,
        )

        self.helper.write_text(source)

        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                self.observation.unlink(missing_ok=True)
                receipt = self.root / f"join-{signum.value}"
                anchor = self.root / f"anchor-{signum.value}"

                (command, environment) = self.fact_command(
                    budget="untimed",
                    additions={"NATIVE_BEHAVIOR": "held-descendant"}
                )

                child_process = subprocess.Popen(
                    command,
                    env=environment | {"NATIVE_JOIN": str(receipt), "NATIVE_ANCHOR": str(anchor)},
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )

                try:
                    deadline = time.monotonic() + NATIVE_FIXTURE_WATCHDOG_SECONDS

                    while (not receipt.exists()) and (time.monotonic() < deadline):
                        time.sleep(0.01)

                    self.assertTrue(receipt.exists(), msg=f"fixture did not publish {receipt.name}")
                    child_process.send_signal(signum)
                    deadline = time.monotonic() + 2

                    while (len(receipt.read_text().splitlines()) < 2) and (time.monotonic() < deadline):
                        time.sleep(0.01)

                    self.assertEqual(["0 false", "1 false"], receipt.read_text().splitlines())
                finally:
                    if anchor.exists():
                        with suppress(ProcessLookupError):
                            os.killpg(int(anchor.read_text()), signal.SIGKILL)

                    try:
                        (_, stderr) = child_process.communicate(timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS)
                    finally:
                        self.retire_probe(child_process)

                    self.retain_cleanup(stderr)

                self.assertEqual(128 + signum, child_process.returncode, msg=stderr)
                self.assertEqual("true\n", (self.root / "retired").read_text())
                self.assert_client_retired()

    def test_retirement_fact_waits_for_anchor_and_drain_joins(self):
        source = self.helper.read_text()
        join = '            if wait "$drain" 2>/dev/null; then drain_status=0; else drain_status=$?; fi\n'

        self.assertEqual(1, source.count(join))
        receipt = self.root / "before-join"
        delayed = '            printf "%s\\n" "$inference_retirement_confirmed" > "$NATIVE_JOIN_FACT"\n' + join

        self.helper.write_text(source.replace(join, delayed, 1))

        (completed_process, fact) = self.run_fact(
            budget="untimed",
            additions={"NATIVE_JOIN_FACT": str(receipt), "NATIVE_BEHAVIOR": "held-descendant"}
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual("false\n", receipt.read_text())
        self.assertEqual("true", fact)
        self.assert_client_retired()

    def test_setup_before_birth_and_post_retirement_cleanup_have_separate_facts(self):
        source = self.helper.read_text()
        creation = "scratch=$(umask 077; mktemp -d /tmp/nmrnet-inference-native.XXXXXXXX 2>/dev/null)"

        self.assertEqual(1, source.count(creation))
        self.helper.write_text(source.replace(creation, "scratch=$(exit 28)", 1))
        (completed_process, fact) = self.run_fact(budget="untimed")

        self.assertEqual(28, completed_process.returncode, msg=completed_process.stderr)
        self.assertEqual("true", fact)
        self.assertFalse(self.observation.exists())
        self.helper.write_text(source)

        for (status, expected) in (("0", 23), ("7", 7)):
            with self.subTest(status=status):
                (completed_process, fact) = self.run_fact(
                    budget="untimed",
                    additions={"NATIVE_STATUS": status, "NATIVE_CLEANUP_FAILURE": "1"}
                )

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("true", fact)
                self.assert_client_retired()

    def test_caller_stops_and_retains_resources_after_unknown_retirement(self):
        sentinel = self.root / "caller-resource"

        sentinel.write_text("still owned")
        (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_CORRUPT_READY": "1"})

        command[2] = (
            'source "$1"; inference_diagnostic=; inference_retirement_confirmed=false; '
            'trap \'status=$?; trap - EXIT; if "$inference_retirement_confirmed"; then /bin/rm -f "$NATIVE_SENTINEL"; fi; '
            'printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
            "inference_native prior 5 discard true; [[ $inference_retirement_confirmed == true ]]; "
            'if inference_native uncertain "$2" discard "$3" "$4" native-client; then status=0; else status=$?; fi; '
            'if ! "$inference_retirement_confirmed"; then exit "$status"; fi; '
            'printf "%s\\n" forbidden > "$NATIVE_SUBSEQUENT"; inference_native forbidden 5 discard true'
        )

        # Corrupt only the second call: the first true fact cannot grant later cleanup.
        source = self.helper.read_text()

        entry = (
            "    inference_result=\n"
            "    inference_retirement_confirmed=true\n"
        )

        self.assertEqual(1, source.count(entry))

        self.helper.write_text(
            source.replace(
                entry,
                entry
                + "    if [[ $operation == prior ]]; then unset NATIVE_CORRUPT_READY; else export NATIVE_CORRUPT_READY=1; fi\n",
                1,
            )
        )

        completed_process = subprocess.run(
            command,
            env=environment | {"NATIVE_SENTINEL": str(sentinel), "NATIVE_SUBSEQUENT": str(self.root / "subsequent")},
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.retain_cleanup(completed_process.stderr)
        self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr)
        self.assertTrue(sentinel.exists())
        self.assertFalse((self.root / "subsequent").exists())
        observed = json.loads(self.control.read_text())

        os.killpg(observed["anchor"], signal.SIGKILL)
        self.assert_retired(observed["anchor"])

    def test_receipt_faults_preserve_status_while_retirement_fact_remains_true(self):
        for (additions, expected) in (
            ({"NATIVE_PUBLICATION_FAILURE": "status"}, 1),
            ({"NATIVE_STATUS_MUTATION": "read-error"}, 1),
            ({"NATIVE_STATUS_MUTATION": "fifo"}, 1),
            ({"NATIVE_DRAIN_FAILURE": "1"}, 33),
        ):
            with self.subTest(additions=additions):
                (completed_process, fact) = self.run_fact(
                    budget="untimed",
                    additions=additions | {"NATIVE_BEHAVIOR": "held-descendant"}
                )

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                self.assertEqual("true", fact)
                self.assert_client_retired()

    def test_real_native_137_is_distinct_from_confirmed_deadline(self):
        completed_process = self.run_native(additions={"NATIVE_STATUS": "137"})

        self.assertEqual(137, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("native client exited with status 137", completed_process.stderr)
        self.assertNotIn("deadline elapsed", completed_process.stderr)
        self.assert_client_retired()

    def run_readied_expiry(self, *, behavior, additions=None):
        """Exercise the actual timeout only after the native TERM handler exists."""
        (command, environment) = self.command(budget="5")
        scenario_environment = environment | {"NATIVE_BEHAVIOR": behavior}

        if additions is not None:
            scenario_environment.update(additions)

        child_process = subprocess.Popen(
            command,
            env=scenario_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_term_handler()
        self.assertIsNone(child_process.poll(), msg="The native client expired before its handler was ready.")
        (stdout, stderr) = child_process.communicate(timeout=12)

        self.retain_cleanup(stderr)
        self.assertEqual("", stdout)

        return (child_process.returncode, stderr)

    def test_resistant_expiry_forwards_term_and_retires_the_full_group(self):
        (status, diagnostic) = self.run_readied_expiry(behavior="resistant")

        self.assertEqual(124, status, msg=diagnostic)
        self.assertIn("deadline elapsed", diagnostic)
        self.assertEqual("TERM\n", (self.root / "term-observed").read_text())
        self.assert_client_retired()

    def test_late_success_after_confirmed_expiry_cannot_report_success(self):
        (status, diagnostic) = self.run_readied_expiry(behavior="late-success")

        self.assertEqual(124, status, msg=diagnostic)
        self.assertIn("deadline elapsed", diagnostic)
        self.assertEqual("completed after TERM\n", (self.root / "late-success-returned").read_text())
        self.assert_client_retired()

    def test_cli_signal_dispositions_are_native(self):
        for budget in ("20", "untimed"):
            with self.subTest(budget=budget):
                completed_process = self.run_native(budget=budget)

                self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
                observed = json.loads(self.observation.read_text())

                self.assertFalse(observed["sigint_ignored"])
                self.assertFalse(observed["sigterm_ignored"])
                self.assertFalse(observed["sighup_ignored"])

    def test_output_eof_is_not_completion(self):
        started = time.monotonic()
        completed_process = self.run_native(additions={"NATIVE_BEHAVIOR": "closed-output", "NATIVE_STATUS": "7"})

        self.assertEqual(7, completed_process.returncode, msg=completed_process.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 0.2)
        self.assert_client_retired()

    def test_signal_cancellation_preserves_status_and_retires_resistant_descendant(self):
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            child_process = None

            try:
                with self.subTest(signal=signum):
                    self.observation.unlink(missing_ok=True)
                    (command, environment) = self.command()

                    child_process = subprocess.Popen(
                        command,
                        env=environment | {"NATIVE_BEHAVIOR": "resistant", "PATH": os.environ["PATH"]},
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        start_new_session=True,
                    )

                    self.await_file(self.observation)
                    child_process.send_signal(signum)
                    (stdout, stderr) = child_process.communicate(timeout=4)

                    self.retain_cleanup(stderr)
                    self.assertEqual(128 + signum, child_process.returncode, msg=stderr)
                    self.assertEqual("", stdout)
                    self.assert_client_retired()
            finally:
                # Settle before the next subcase can reuse its observation path.
                # A cleanup failure outside subTest prevents another scenario.
                try:
                    if (child_process is not None) and (child_process.poll() is None):
                        child_process.send_signal(signal.SIGTERM)

                        try:
                            (_, stderr) = child_process.communicate(timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS)

                            self.retain_cleanup(stderr)
                        finally:
                            self.retire_probe(child_process)
                finally:
                    if self.observation.exists():
                        observed = json.loads(self.observation.read_text())

                        for key in ("pid", "descendant"):
                            if key in observed:
                                self.kill_recorded_fixture(observed[key])

    def await_file(self, path):
        deadline = time.monotonic() + 3

        while (not path.exists()) and (time.monotonic() < deadline):
            time.sleep(0.01)

        self.assertTrue(path.exists(), msg=f"fixture did not publish {path.name}")

    def retire_probe(self, process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=3)

    def test_birth_cancellation_never_releases_native_dispatch(self):
        source = self.helper.read_text()
        capture = "    leader=$!\n"

        self.assertEqual(1, source.count(capture))

        delayed = ('    printf "%s\\n" "$!" "$scratch" > "$NATIVE_BIRTH"\n'
            '    sleep 0.25\n') + capture

        self.helper.write_text(source.replace(capture, delayed, 1))
        birth = self.root / "birth"

        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                birth.unlink(missing_ok=True)
                (command, environment) = self.command()

                child_process = subprocess.Popen(
                    command,
                    env=environment | {"NATIVE_BIRTH": str(birth)},
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )

                self.addCleanup(self.retire_probe, child_process)
                self.await_file(birth)
                (anchor, _) = birth.read_text().splitlines()

                child_process.send_signal(signum)
                (_, stderr) = child_process.communicate(timeout=4)

                self.retain_cleanup(stderr)
                self.assertEqual(128 + signum, child_process.returncode, msg=stderr)
                self.assert_retired(int(anchor))
                self.assertFalse(self.observation.exists(), msg="cancelled birth dispatched a native client")

    def test_failed_startup_with_no_writer_joins_the_drainer(self):
        source = self.helper.read_text()
        launch = '        exec bash -c "$anchor_program" bash "$scratch/status" "$owning_parent" "$budget" "$timed_program" "$deadline_signal" "$grace" "$@"'

        self.assertEqual(1, source.count(launch))
        source = source.replace(launch, "        exit 28", 1)
        source = source.replace('    ) 2>/dev/null > "$scratch/output" 2>&1 &', "    ) > /dev/null 2>&1 &", 1)

        source = source.replace(
            "    drain=$!\n",
            ('    drain=$!\n'
                '    printf "%s\\n" "$drain" > "$NATIVE_DRAIN"\n'),
            1,
        )

        self.helper.write_text(source)
        receipt = self.root / "drain"
        completed_process = self.run_native(additions={"NATIVE_DRAIN": str(receipt)})

        self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("native anchor did not publish", completed_process.stderr)
        self.assert_retired(int(receipt.read_text()))
        self.assertFalse(self.observation.exists())

    def test_ready_or_release_publication_failure_blocks_dispatch(self):
        for (phase, expected) in (
            ("ready", 1),
            ("release", 29),
            ("release-fifo", 1),
            ("release-directory", 1),
            ("release-symlink", 1),
        ):
            with self.subTest(phase=phase):
                completed_process = self.run_native(additions={"NATIVE_PUBLICATION_FAILURE": phase})

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                self.assertFalse(self.observation.exists())
                self.assert_retired(json.loads(self.control.read_text())["anchor"])

    def test_corrupt_ready_receipt_retains_uncertain_state_without_dispatch(self):
        receipt = self.root / "drain"

        source = (
            self.helper
            .read_text()
            .replace(
                "    drain=$!\n",
                '    drain=$!\n'
                '    printf "%s\\n" "$drain" > "$NATIVE_DRAIN"\n',
                1,
            )
        )

        self.helper.write_text(source)
        completed_process = self.run_native(additions={"NATIVE_CORRUPT_READY": "1", "NATIVE_DRAIN": str(receipt)})

        self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("Cannot confirm native client retirement", completed_process.stderr)
        self.assertFalse(self.observation.exists())
        observed = json.loads(self.control.read_text())

        self.assertTrue(pathlib.Path(observed["directory"]).is_dir())

        # This external probe owns the finite injected anchor and retires it;
        # production correctly made no group effect from its corrupted receipt.
        os.killpg(observed["anchor"], signal.SIGKILL)

        self.assert_retired(observed["anchor"])
        self.assert_retired(int(receipt.read_text()))

    def test_terminal_publication_failure_is_prompt_and_retires_held_descendant(self):
        for phase in ("status", "printf"):
            with self.subTest(phase=phase):
                failed_at = self.root / (phase + "-failed-at")

                if phase == "printf":
                    source = self.helper.read_text()
                    terminal = '        if { printf "%s\\n" "$status" > "$receipt.pending" \\\n'

                    self.assertEqual(1, source.count(terminal))

                    # Fail the first write step through the same timestamped
                    # fixture used for a failed final status rename.
                    self.helper.write_text(
                        source.replace(terminal, '        if { mv -- "$receipt.ready" "$receipt.printf" \\\n', 1)
                    )

                completed_process = self.run_native(
                    additions={
                        "NATIVE_PUBLICATION_FAILURE": phase,
                        "NATIVE_BEHAVIOR": "held-descendant",
                        "NATIVE_PUBLICATION_FAILED_AT": str(failed_at),
                    }
                )

                returned_at = time.monotonic()

                self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr)
                self.assertTrue(failed_at.is_file(), msg="Publication fault was not observed")
                self.assertLess(returned_at - float(failed_at.read_text()), 3)
                self.assertIn("publication failed; the client status is unobserved", completed_process.stderr)
                self.assert_client_retired()

    def test_status_read_and_byte_mutations_retire_before_cleanup(self):
        for (mutation, expected) in (
            ("read-error", 1),
            ("symlink", 1),
            ("fifo", 1),
            ("directory", 1),
            ("deadline-fifo", 1),
            ("deadline-directory", 1),
            ("deadline-symlink", 1),
            ("nul", 2),
            ("cr", 2),
            ("missing-lf", 2),
            ("extra-lf", 2),
            ("extra-line", 2),
            ("negative", 2),
            ("256", 2),
            ("text", 2),
        ):
            with self.subTest(mutation=mutation):
                completed_process = self.run_native(
                    additions={"NATIVE_STATUS_MUTATION": mutation, "NATIVE_BEHAVIOR": "held-descendant"}
                )

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)

                if mutation.startswith("deadline-"):
                    self.assertIn("native deadline receipt", completed_process.stderr)
                else:
                    self.assertIn("native completion receipt", completed_process.stderr)

                self.assert_client_retired()

    def test_failed_expiry_publication_cannot_claim_a_confirmed_deadline(self):
        (status, diagnostic) = self.run_readied_expiry(
            behavior="resistant",
            additions={"NATIVE_PUBLICATION_FAILURE": "deadline"}
        )

        self.assertEqual(1, status, msg=diagnostic)
        self.assertIn("publication failed", diagnostic)
        self.assertNotIn("deadline elapsed", diagnostic)
        self.assertEqual("TERM\n", (self.root / "term-observed").read_text())
        self.assert_client_retired()

    def test_drain_failure_preserves_native_failure_and_rejects_success(self):
        for (native_status, expected) in (("0", 33), ("7", 7)):
            with self.subTest(status=native_status):
                completed_process = self.run_native(
                    additions={"NATIVE_STATUS": native_status, "NATIVE_DRAIN_FAILURE": "1"}
                )

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                self.assert_client_retired()

    def test_cancellation_wins_over_terminal_publication_failure(self):
        completed_process = self.run_native(
            additions={
                "NATIVE_PUBLICATION_FAILURE": "status",
                "NATIVE_CANCEL_PUBLICATION": "1",
                "NATIVE_BEHAVIOR": "held-descendant",
            }
        )

        self.assertEqual(143, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("interrupted", completed_process.stderr)
        self.assert_client_retired()

    def test_cleanup_preserves_primary_and_traps_are_restored(self):
        for effect in ("1", "after-delete"):
            for (native_status, expected) in (("0", 23), ("7", 7)):
                with self.subTest(effect=effect, status=native_status):
                    completed_process = self.run_native(
                        additions={"NATIVE_STATUS": native_status, "NATIVE_CLEANUP_FAILURE": effect}
                    )

                    self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)

                    if native_status == "0":
                        self.assertIn(
                            "Cannot confirm native client evidence directory removal; attempted path",
                            completed_process.stderr,
                        )

                        self.assertNotIn("retained", completed_process.stderr)
                    else:
                        self.assertIn("Cannot remove native client", completed_process.stderr)

                    scratch = pathlib.Path(json.loads(self.control.read_text())["directory"])

                    self.assertEqual((effect == "1") or (native_status == "7"), scratch.exists())
                    self.assert_client_retired()

        (command, _) = self.command()

        command[2] = (
            'trap ":" HUP INT TERM USR1; before=$(trap -p HUP INT TERM USR1); source "$1"; '
            "inference_diagnostic=; "
            'trap \'status=$?; trap - EXIT; printf "%s" "$inference_diagnostic" >&2; exit "$status"\' EXIT; '
            'inference_native probe "$2" discard true; [[ $(trap -p HUP INT TERM USR1) == "$before" ]]'
        )

        trap_probe_run = subprocess.run(command, env=os.environ, text=True, capture_output=True, timeout=5, check=False)

        self.assertEqual(0, trap_probe_run.returncode, msg=trap_probe_run.stderr)

    def test_ignored_caller_signals_preserve_deadlines_and_restore_dispositions(self):
        program = r'''source "$1"
trap '' HUP INT TERM
before=$(trap -p HUP INT TERM)
status=0
"$2" ignored-parent-deadline 0.1 "$3" bash -c 'sleep 5' || status=$?
[[ $(trap -p HUP INT TERM) == "$before" ]] || exit 97
printf '%s %s %s\n' "$status" "$inference_cancellation_status" "$inference_retirement_confirmed"
printf '%s' "$inference_diagnostic" >&2
'''

        for entry in ('inference_native', 'container_native'):
            for disposition in ('stdio', 'discard'):
                with self.subTest(entry=entry, disposition=disposition):
                    result = subprocess.run(
                        ['bash', '-euc', program, 'bash', str(self.helper), entry, disposition],
                        env=os.environ,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )

                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual('124 0 true\n', result.stdout)
                    self.assertIn('deadline elapsed', result.stderr)

    def test_cleanup_cancellation_preserves_signal_status_and_actual_directory_effect(self):
        for effect in ("1", "after-delete"):
            for native_status in ("0", "7"):
                for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                    with self.subTest(effect=effect, status=native_status, signal=signum):
                        (completed_process, fact) = self.run_fact(
                            budget="untimed",
                            additions={
                                "NATIVE_STATUS": native_status,
                                "NATIVE_CLEANUP_FAILURE": effect,
                                "NATIVE_CANCEL_CLEANUP": str(signum),
                            },
                        )

                        self.assertEqual(128 + signum, completed_process.returncode, msg=completed_process.stderr)
                        self.assertEqual("true", fact)
                        scratch = pathlib.Path(json.loads(self.control.read_text())["directory"])

                        self.assertEqual((effect == "1") or (native_status == "7"), scratch.exists())

                        if native_status == "0":
                            self.assertIn("evidence directory removal; attempted path", completed_process.stderr)
                            self.assertNotIn("retained", completed_process.stderr)

                        self.assert_client_retired()

    def _returned_diagnostic(self):
        diagnostic = self.root / "diagnostic"
        reset = self.root / "reset"

        completed_process = subprocess.run(
            [
                "/bin/bash",
                "-euc",
                'source "$1"; inference_diagnostic=poison; '
                'if inference_native probe untimed discard "$2" "$3" native-client; then primary=0; else primary=$?; fi; '
                'printf "%s" "$inference_diagnostic" > "$NATIVE_DIAGNOSTIC"; '
                "inference_native next untimed discard true; "
                'printf "%s" "$inference_diagnostic" > "$NATIVE_RESET"; exit "$primary"',
                "bash",
                str(self.helper),
                sys.executable,
                str(pathlib.Path(__file__).resolve()),
            ],
            env=self.environment
            | {
                "PATH": os.environ["PATH"],
                "NATIVE_STATUS": "7",
                "NATIVE_BEHAVIOR": "stream-finite",
                "NATIVE_DIAGNOSTIC": str(diagnostic),
                "NATIVE_RESET": str(reset),
            },
            capture_output=True,
            # Two ownership admissions may each take ten seconds. This is a
            # watchdog for both calls and retirement, not a latency assertion.
            timeout=25,
            check=False,
        )

        self.assertEqual(7, completed_process.returncode, msg=completed_process.stderr.decode())
        text = diagnostic.read_text()

        self.retain_cleanup(text)
        self.assertNotIn("poison", text)
        self.assertIn("native client exited with status 7", text)
        match = re.search(r"retained at (/tmp/nmrnet-inference-native\.[A-Za-z0-9]+/command\.log)", text)

        self.assertIsNotNone(match, msg=text)

        self.assertEqual(
            (b"stdout\0\r\n"
                b"stderr\0\r\n"),
            pathlib.Path(match.group(1)).read_bytes(),
        )

        self.assertEqual(b"", reset.read_bytes())
        self.assert_client_retired()

        return completed_process

    def test_returned_diagnostic_resets_before_next_call(self):
        self._returned_diagnostic()

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_returned_diagnostic_is_not_printed(self):
        completed_process = self._returned_diagnostic()

        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)


class StdioNativeTests(unittest.TestCase):
    # Reuse the existing finite filesystem/process fixture, not captured tests.
    setUp = CapturedNativeTests.setUp

    command = CapturedNativeTests.command
    await_file = CapturedNativeTests.await_file
    assert_retired = CapturedNativeTests.assert_retired
    assert_client_retired = CapturedNativeTests.assert_client_retired
    retain_cleanup = CapturedNativeTests.retain_cleanup
    kill_recorded_fixture = CapturedNativeTests.kill_recorded_fixture

    test_stdio_anchor_join_interruption_retries = (
        CapturedNativeTests.test_anchor_join_interruption_retries_before_confirming_retirement
    )

    def fact_command(self, *, budget, additions):
        (command, environment) = CapturedNativeTests.fact_command(self, budget=budget, additions=additions)

        self.assertEqual(1, command[2].count(" discard "))
        command[2] = command[2].replace(" discard ", " stdio ", 1)

        return (command, environment)

    def run_stdio(self, *, budget, additions):
        (command, environment) = self.fact_command(budget=budget, additions=additions)

        completed_process = subprocess.run(
            command,
            env=environment,
            capture_output=True,
            timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS,
            check=False
        )

        self.retain_cleanup(completed_process.stderr.decode(errors="replace"))

        return (completed_process, (self.root / "retired").read_text().strip())

    def test_publication_fault_is_owned_at_construction(self):
        with patch.dict(os.environ, {"NATIVE_PUBLICATION_FAILURE": "status"}):
            self.setUp()

        (completed_process, fact) = self.run_stdio(budget="untimed", additions={})

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)
        self.assertEqual("true", fact)
        self.assert_client_retired()

    def test_missing_publication_fault_blocks_only_mv(self):
        del self.environment["NATIVE_PUBLICATION_FAILURE"]
        (source, target) = (self.root / "publication.pending", self.root / "status")

        source.write_bytes(b"unpublished bytes\n")
        before = (source.read_bytes(), source.stat().st_ino)

        completed_process = subprocess.run(
            [str(self.bin / "mv"), "-T", "--", str(source), str(target)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertIn(b"KeyError: 'NATIVE_PUBLICATION_FAILURE'", completed_process.stderr)
        self.assertEqual(before, (source.read_bytes(), source.stat().st_ino))
        self.assertFalse(target.exists())
        self.assertFalse(self.control.exists())

        completed_process = subprocess.run(
            [str(self.bin / "head"), "-c", "3", str(source)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(before[0][:3], completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)

        completed_process = subprocess.run(
            [str(self.bin / "rm"), "-f", "--", str(source)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)
        self.assertFalse(source.exists())
        self.assertFalse(target.exists())
        self.assertFalse(self.control.exists())

    def test_status_mutation_is_owned_at_construction(self):
        with patch.dict(os.environ, {"NATIVE_STATUS_MUTATION": "text"}):
            self.setUp()

        (completed_process, fact) = self.run_stdio(budget="untimed", additions={})

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)
        self.assertEqual("true", fact)
        self.assert_client_retired()

    def test_missing_status_mutation_blocks_only_status_publish_and_read(self):
        del self.environment["NATIVE_STATUS_MUTATION"]
        (source, target) = (self.root / "publication.pending", self.root / "status")

        source.write_bytes(b"unpublished bytes\n")
        before = (source.read_bytes(), source.stat().st_ino)
        read_status = self.root / "read/status"

        read_status.parent.mkdir()
        read_status.write_bytes(b"7\n")
        read_before = (read_status.read_bytes(), read_status.stat().st_ino)

        for command in (
            [str(self.bin / "mv"), "-T", "--", str(source), str(target)],
            [str(self.bin / "head"), "-c", "1", str(read_status)],
        ):
            with self.subTest(command=command[0]):
                completed_process = subprocess.run(
                    command,
                    env=self.environment,
                    capture_output=True,
                    timeout=5,
                    check=False
                )

                self.assertEqual(1, completed_process.returncode, msg=completed_process.stderr.decode())
                self.assertEqual(b"", completed_process.stdout)
                self.assertIn(b"KeyError: 'NATIVE_STATUS_MUTATION'", completed_process.stderr)
                self.assertEqual(before, (source.read_bytes(), source.stat().st_ino))
                self.assertEqual(read_before, (read_status.read_bytes(), read_status.stat().st_ino))
                self.assertFalse(target.exists())
                self.assertEqual({"anchor": 0, "directory": str(self.root)}, json.loads(self.control.read_text()))

        ordinary = self.root / "ordinary"

        completed_process = subprocess.run(
            [str(self.bin / "mv"), "-T", "--", str(source), str(ordinary)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)
        self.assertFalse(source.exists())
        self.assertEqual(before, (ordinary.read_bytes(), ordinary.stat().st_ino))

        completed_process = subprocess.run(
            [str(self.bin / "head"), "-c", "3", str(ordinary)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(before[0][:3], completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)

        completed_process = subprocess.run(
            [str(self.bin / "rm"), "-f", "--", str(ordinary)],
            env=self.environment,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual(b"", completed_process.stdout)
        self.assertEqual(b"", completed_process.stderr)
        self.assertFalse(ordinary.exists())
        self.assertFalse(target.exists())
        self.assertEqual(read_before, (read_status.read_bytes(), read_status.stat().st_ino))
        self.assertEqual({"anchor": 0, "directory": str(self.root)}, json.loads(self.control.read_text()))

    def test_native_behavior_is_owned_and_missing_behavior_fails_before_observation(self):
        with patch.dict(os.environ, {"NATIVE_BEHAVIOR": "stream-finite"}):
            self.setUp()

        (finite_stream_run, fact) = self.run_stdio(budget="untimed", additions={})

        self.assertEqual(0, finite_stream_run.returncode, msg=finite_stream_run.stderr.decode())
        self.assertEqual(b"", finite_stream_run.stdout)
        self.assertEqual(b"", finite_stream_run.stderr)
        self.assertEqual("true", fact)
        self.assert_client_retired()

        self.setUp()
        del self.environment["NATIVE_BEHAVIOR"]

        missing_behavior_run = subprocess.run(
            [sys.executable, str(pathlib.Path(__file__).resolve()), "native-client"],
            env=self.environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(1, missing_behavior_run.returncode, msg=missing_behavior_run.stderr.decode())
        self.assertEqual(b"", missing_behavior_run.stdout)
        self.assertIn(b"KeyError: 'NATIVE_BEHAVIOR'", missing_behavior_run.stderr)
        self.assertFalse(self.observation.exists())
        self.assertFalse(self.observation.with_suffix(".pending").exists())

    def retire_probe(self, process):
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.communicate(timeout=3)

    def test_stdout_and_stderr_stream_binary_bytes_while_native_is_alive(self):
        (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_BEHAVIOR": "stream-live"})

        child_process = subprocess.Popen(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True
        )

        self.addCleanup(self.retire_probe, child_process)

        for (pipe, expected) in ((child_process.stdout, b"stdout\0\r\n"), (child_process.stderr, b"stderr\0\r\n")):
            self.assertEqual([pipe], select.select([pipe], [], [], NATIVE_FIXTURE_WATCHDOG_SECONDS)[0])
            self.assertEqual(expected, os.read(pipe.fileno(), len(expected)))

        self.assertIsNone(child_process.poll())
        self.assertFalse((self.root / "retired").exists())
        observed = json.loads(self.observation.read_text())
        control = json.loads(self.control.read_text())
        scratch = pathlib.Path(control["directory"])

        self.assertFalse((scratch / "output").exists())
        self.assertFalse((scratch / "command.log").exists())
        self.assertTrue(observed["stdin_eof"])
        child_process.send_signal(signal.SIGTERM)
        (_, stderr) = child_process.communicate(timeout=4)

        self.retain_cleanup(stderr.decode())
        self.assertEqual(143, child_process.returncode, msg=stderr.decode())
        self.assertEqual("true\n", (self.root / "retired").read_text())
        self.assert_client_retired()

    def test_stdout_and_stderr_over_eight_mib_are_not_capped(self):
        (completed_process, fact) = self.run_stdio(budget="untimed", additions={"NATIVE_BEHAVIOR": "stream-large"})
        expected = bytes(range(256)) * 32769

        self.assertEqual(len(expected), len(completed_process.stdout))
        self.assertEqual(len(expected), len(completed_process.stderr))
        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr[:200].decode(errors="replace"))
        self.assertEqual(expected, completed_process.stdout)
        self.assertEqual(expected, completed_process.stderr)
        self.assertEqual("true", fact)
        self.assert_client_retired()

    def test_status_and_signal_dispositions_match_timed_and_untimed_calls(self):
        for budget in ("20", "untimed"):
            for status in (0, 7, 137):
                with self.subTest(budget=budget, status=status):
                    (completed_process, fact) = self.run_stdio(
                        budget=budget,
                        additions={"NATIVE_BEHAVIOR": "stream-finite", "NATIVE_STATUS": str(status)}
                    )

                    self.assertEqual(status, completed_process.returncode, msg=completed_process.stderr.decode())
                    self.assertEqual(b"stdout\0\r\n", completed_process.stdout)
                    self.assertEqual(b"stderr\0\r\n", completed_process.stderr)
                    self.assertNotIn(b"private capped output", completed_process.stderr)
                    self.assertNotIn(b"command.log", completed_process.stderr)
                    self.assertEqual("true", fact)
                    observed = json.loads(self.observation.read_text())

                    for key in ("sigint_ignored", "sigterm_ignored", "sighup_ignored"):
                        self.assertFalse(observed[key], msg=key)

                    self.assertTrue(observed["stdin_eof"])
                    self.assert_client_retired()

    def test_native_closed_outputs_do_not_establish_completion(self):
        (command, environment) = self.fact_command(
            budget="untimed",
            additions={"NATIVE_BEHAVIOR": "closed-output", "NATIVE_STATUS": "7"}
        )

        child_process = subprocess.Popen(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_file(self.root / "outputs-closed")
        observed = json.loads(self.observation.read_text())

        self.assertFalse(pathlib.Path("/proc", str(observed["pid"]), "fd", "1").exists())
        self.assertFalse(pathlib.Path("/proc", str(observed["pid"]), "fd", "2").exists())
        self.assertIsNone(child_process.poll())
        self.assertFalse((self.root / "retired").exists())
        (_, stderr) = child_process.communicate(timeout=4)

        self.assertEqual(7, child_process.returncode, msg=stderr.decode())
        self.assertEqual("true\n", (self.root / "retired").read_text())
        self.assert_client_retired()

    def test_held_public_pipe_descendant_is_retired_before_true_fact(self):
        (completed_process, fact) = self.run_stdio(
            budget="untimed",
            additions={"NATIVE_BEHAVIOR": "held-descendant", "NATIVE_STATUS": "7"}
        )

        self.assertEqual(7, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual("true", fact)
        self.assert_client_retired()

    def test_blocked_public_output_cancellation_retires_every_owned_process(self):
        for stream in ("stdout", "stderr"):
            for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                with self.subTest(stream=stream, signal=signum):
                    self.observation.unlink(missing_ok=True)
                    (self.root / "write-complete").unlink(missing_ok=True)
                    (self.root / "retired").unlink(missing_ok=True)

                    (command, environment) = self.fact_command(
                        budget="untimed",
                        additions={
                            "NATIVE_BEHAVIOR": "blocked-output",
                            "NATIVE_BLOCK_STREAM": stream,
                            "NATIVE_CLEANUP_FAILURE": "after-delete",
                        },
                    )

                    # The helper returns the diagnostic; publishing that result
                    # to this deliberately full pipe is the harness's decision.
                    diagnostic = self.root / "stdio-cleanup-diagnostic"

                    publication = 'printf "%s" "$inference_diagnostic" >&2'

                    self.assertEqual(1, command[2].count(publication))

                    command[2] = command[2].replace(
                        publication,
                        'printf "%s" "$inference_diagnostic" > "$NATIVE_STDIO_DIAGNOSTIC"',
                        1
                    )

                    environment["NATIVE_STDIO_DIAGNOSTIC"] = str(diagnostic)

                    child_process = subprocess.Popen(
                        command,
                        env=environment,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        start_new_session=True
                    )

                    self.addCleanup(self.retire_probe, child_process)
                    self.await_file(self.observation)
                    observed = json.loads(self.observation.read_text())
                    wait_channel = pathlib.Path("/proc", str(observed["pid"]), "wchan")
                    deadline = time.monotonic() + 2

                    while (
                        (wait_channel.read_text().strip() not in {"pipe_write", "anon_pipe_write"}) and
                        (
                            time.monotonic() < deadline
                        )
                    ):
                        time.sleep(0.01)

                    self.assertIn(wait_channel.read_text().strip(), {"pipe_write", "anon_pipe_write"})
                    self.assertFalse((self.root / "write-complete").exists())

                    try:
                        child_process.send_signal(signum)

                        # Keep both consumers unread until owner exit.
                        # communicate would drain a full stderr pipe and conceal owner writes.
                        self.assertEqual(128 + signum, child_process.wait(timeout=4))

                        self.assertEqual("true\n", (self.root / "retired").read_text())
                        self.assert_client_retired()
                        self.assertFalse(pathlib.Path(json.loads(self.control.read_text())["directory"]).exists())
                        scratch = json.loads(self.control.read_text())["directory"]

                        self.assertEqual(
                            f"Cannot confirm native client evidence directory removal; attempted path {scratch} (status 23).\n",
                            diagnostic.read_text(),
                        )
                    finally:
                        for identifier in (observed["pid"], observed["descendant"]):
                            self.kill_recorded_fixture(identifier)

                        if child_process.poll() is None:
                            os.killpg(child_process.pid, signal.SIGKILL)

                        (_, stderr) = child_process.communicate(timeout=4)

                        self.retain_cleanup(stderr.decode())

    def test_first_stdio_child_sees_false_before_pid_capture_and_birth_cancellation(self):
        source = self.helper.read_text()
        launch = '        bash -c "$anchor_program" bash "$scratch/status" "$owning_parent" "$budget" "$timed_program" "$deadline_signal" "$grace" "$@" &\n'

        self.assertEqual(1, source.count(launch))

        sampled = (
            '        (printf "%s\\n" "$inference_retirement_confirmed" "$BASHPID" > "$NATIVE_BIRTH"; '
            'exec bash -c "$anchor_program" bash "$scratch/status" "$owning_parent" "$budget" "$timed_program" "$deadline_signal" "$grace" "$@") &\n'
        )

        source = source.replace(launch, sampled, 1)
        capture = "    leader=$!\n"

        self.assertEqual(1, source.count(capture))
        self.helper.write_text(source.replace(capture, "    sleep 0.25\n" + capture, 1))
        receipt = self.root / "birth"

        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                receipt.unlink(missing_ok=True)
                (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_BIRTH": str(receipt)})

                child_process = subprocess.Popen(
                    command,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True
                )

                self.addCleanup(self.retire_probe, child_process)
                self.await_file(receipt)
                (fact, anchor) = receipt.read_text().splitlines()

                self.assertEqual("false", fact)
                child_process.send_signal(signum)
                (_, stderr) = child_process.communicate(timeout=4)

                self.assertEqual(128 + signum, child_process.returncode, msg=stderr.decode())
                self.assertEqual("true\n", (self.root / "retired").read_text())
                self.assert_retired(int(anchor))
                self.assertFalse(self.observation.exists())

    def test_stdio_cleanup_failure_returns_attempt_truth_without_changing_native_streams(self):
        for effect in ("1", "after-delete"):
            for (native_status, expected) in (("0", 23), ("7", 7)):
                with self.subTest(effect=effect, status=native_status):
                    diagnostic = self.root / "stdio-removal-diagnostic"
                    outcome = self.root / "stdio-removal-outcome"

                    script = (
                        'source "$1"; inference_diagnostic=; '
                        "trap 'status=$?; trap - EXIT; "
                        'printf "%s %s %s\\n" "$status" "$inference_cancellation_status" "$inference_retirement_confirmed" > "$NATIVE_STDIO_OUTCOME"; '
                        'printf "%s" "$inference_diagnostic" > "$NATIVE_STDIO_DIAGNOSTIC"; exit "$status"\' EXIT; '
                        'inference_native probe untimed stdio "$2" "$3" native-client'
                    )

                    completed_process = subprocess.run(
                        [
                            "/bin/bash",
                            "-euc",
                            script,
                            "bash",
                            str(self.helper),
                            sys.executable,
                            str(pathlib.Path(__file__).resolve()),
                        ],
                        env=self.environment
                        | {
                            "NATIVE_STATUS": native_status,
                            "NATIVE_BEHAVIOR": "stream-finite",
                            "NATIVE_CLEANUP_FAILURE": effect,
                            "NATIVE_STDIO_OUTCOME": str(outcome),
                            "NATIVE_STDIO_DIAGNOSTIC": str(diagnostic),
                        },
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=NATIVE_FIXTURE_WATCHDOG_SECONDS,
                        check=False,
                    )

                    self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr)
                    self.assertEqual(b"stdout\0\r\n", completed_process.stdout)
                    self.assertEqual(b"stderr\0\r\n", completed_process.stderr)
                    self.assertEqual(f"{expected} 0 true\n", outcome.read_text())
                    scratch = pathlib.Path(json.loads(self.control.read_text())["directory"])
                    payload = diagnostic.read_text()

                    self.retain_cleanup(payload)

                    self.assertEqual(
                        f"Cannot confirm native client evidence directory removal; attempted path {scratch} (status 23).\n",
                        payload,
                    )

                    self.assertNotIn("retained", payload)
                    self.assertEqual(effect == "1", scratch.exists())
                    self.assert_client_retired()

    def test_receipt_and_startup_faults_do_not_invent_capture_evidence(self):
        for (additions, expected, fact) in (
            ({"NATIVE_PUBLICATION_FAILURE": "ready"}, 1, "false"),
            ({"NATIVE_PUBLICATION_FAILURE": "release"}, 29, "true"),
            ({"NATIVE_PUBLICATION_FAILURE": "status", "NATIVE_BEHAVIOR": "held-descendant"}, 1, "true"),
            ({"NATIVE_STATUS_MUTATION": "fifo", "NATIVE_BEHAVIOR": "held-descendant"}, 1, "true"),
            ({"NATIVE_STATUS_MUTATION": "read-error", "NATIVE_BEHAVIOR": "held-descendant"}, 1, "true"),
            ({"NATIVE_CLEANUP_FAILURE": "1"}, 23, "true"),
            ({"NATIVE_CLEANUP_FAILURE": "1", "NATIVE_STATUS": "7"}, 7, "true"),
            ({"NATIVE_CLEANUP_FAILURE": "after-delete"}, 23, "true"),
            ({"NATIVE_CLEANUP_FAILURE": "after-delete", "NATIVE_STATUS": "7"}, 7, "true"),
        ):
            with self.subTest(additions=additions):
                (completed_process, observed_fact) = self.run_stdio(budget="untimed", additions=additions)

                self.assertEqual(expected, completed_process.returncode, msg=completed_process.stderr.decode())
                self.assertEqual(fact, observed_fact)
                self.assertNotIn(b"command.log", completed_process.stderr)
                self.assertNotIn(b"private capped output", completed_process.stderr)

                if additions.get("NATIVE_CLEANUP_FAILURE") == "after-delete":
                    self.assertFalse(pathlib.Path(json.loads(self.control.read_text())["directory"]).exists())
                    scratch = json.loads(self.control.read_text())["directory"]

                    self.assertEqual(
                        f"Cannot confirm native client evidence directory removal; attempted path {scratch} (status 23).\n".encode(),
                        completed_process.stderr,
                    )

                self.assert_retired(json.loads(self.control.read_text())["anchor"])

                if self.observation.exists():
                    self.assert_client_retired()

    def test_fact_is_false_before_anchor_join(self):
        source = self.helper.read_text()
        join = '            wait "$leader" 2>/dev/null || :\n'

        self.assertEqual(1, source.count(join))
        receipt = self.root / "before-join"

        self.helper.write_text(
            source.replace(
                join,
                '            printf "%s\\n" "$inference_retirement_confirmed" > "$NATIVE_JOIN_FACT"\n' + join,
                1
            )
        )

        (completed_process, fact) = self.run_stdio(budget="untimed", additions={"NATIVE_JOIN_FACT": str(receipt)})

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr.decode())
        self.assertEqual("false\n", receipt.read_text())
        self.assertEqual("true", fact)

    def test_unknown_retirement_exit_is_not_public_pipe_eof(self):
        (command, environment) = self.fact_command(budget="untimed", additions={"NATIVE_BEHAVIOR": "stream-live"})

        child_process = subprocess.Popen(
            command,
            env=environment | {"PATH": os.environ["PATH"]},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        self.addCleanup(self.retire_probe, child_process)
        self.await_file(self.observation)
        observed = json.loads(self.observation.read_text())

        os.kill(observed["parent"], signal.SIGKILL)

        try:
            self.assertEqual(1, child_process.wait(timeout=4))
            self.assertEqual("false\n", (self.root / "retired").read_text())

            for pipe in (child_process.stdout, child_process.stderr):
                os.set_blocking(pipe.fileno(), False)

                while True:
                    try:
                        chunk = os.read(pipe.fileno(), 4096)
                    except BlockingIOError:
                        break

                    self.assertNotEqual(b"", chunk, msg="unconfirmed surviving writer unexpectedly reached EOF")

            self.assertTrue(pathlib.Path("/proc", str(observed["descendant"])).exists())
        finally:
            self.kill_recorded_fixture(observed["pid"])
            self.kill_recorded_fixture(observed["descendant"])

        for pipe in (child_process.stdout, child_process.stderr):
            os.set_blocking(pipe.fileno(), True)

        (_, stderr) = child_process.communicate(timeout=4)

        self.retain_cleanup(stderr.decode())
        self.assertNotIn(b"command.log", stderr)


class ControllerNativeTests(unittest.TestCase):
    """Qualify cooperative controller completion once for all provider callers."""

    def setUp(self) -> None:
        # Compose the finite files/tools without discovering its original tests.
        self.fixture = CapturedNativeTests()

        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.helper = self.fixture.helper

    # silent-defaults: allow-contract -- The local probe declares ordinary status 0, no hold and untimed stdio; explicit overrides select scenarios; proof=tests/repository/test_inference_native.py::ControllerNativeTests.test_ordinary_status_and_closed_entry_contract_preserve_provenance
    def launch(
        self,
        *,
        status: int = 0,
        hold: bool = False,
        budget: str = "untimed",
        result: str = "stdio",
        prefix: str = "",
        additions: dict[str, str] | None = None,
    ) -> subprocess.Popen[bytes]:
        for name in (
            "client.json",
            "control.json",
            "signals",
            "finish",
            "outcome",
            "diagnostic",
            "pre-release-phase",
            "pre-release-cancelled",
            "pre-release-continue",
        ):
            (self.root / name).unlink(missing_ok=True)

        # silent-defaults: allow-contract -- The hold argument becomes an explicit closed 0/1 fixture selector; proof=tests/repository/test_inference_native.py::ControllerNativeTests.test_original_signals_wait_for_the_same_delayed_completion
        environment = self.fixture.environment | {
            "NATIVE_STATUS": str(status),
            "CONTROLLER_HOLD": "1" if hold else "0",
            "CONTROLLER_ROOT": str(self.root),
        }

        if additions is not None:
            environment |= additions

        command = [
            "/bin/bash",
            "-euc",
            'source "$1"; inference_diagnostic=; inference_cancellation_status=0; '
            "trap 'status=$?; trap - EXIT; "
            'printf "%s %s %s\\n" "$status" "$inference_cancellation_status" "$inference_retirement_confirmed" > "$CONTROLLER_ROOT/outcome"; '
            'printf "%s" "$inference_diagnostic" > "$CONTROLLER_ROOT/diagnostic"; exit "$status"\' EXIT; '
            + prefix
            + 'controller_native probe "$2" "$3" "$4" "$5" controller-client',
            "bash",
            str(self.helper),
            budget,
            result,
            sys.executable,
            str(pathlib.Path(__file__).resolve()),
        ]

        stdout = (self.root / "stdout").open("wb")
        stderr = (self.root / "stderr").open("wb")

        self.addCleanup(stdout.close)
        self.addCleanup(stderr.close)

        return subprocess.Popen(command, env=environment, stdout=stdout, stderr=stderr, start_new_session=True)

    # silent-defaults: allow-contract -- Four seconds bounds fixture observation while WNOWAIT retains the caller identity for retirement checks; proof=tests/repository/test_inference_native.py::ControllerNativeTests.test_original_signals_wait_for_the_same_delayed_completion
    def wait_terminal(self, process: subprocess.Popen[bytes], *, seconds: float = 4) -> os.waitid_result:
        deadline = time.monotonic() + seconds

        while time.monotonic() < deadline:
            observed = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)

            if observed is not None:
                return observed

            time.sleep(0.01)

        raise self.failureException("The owned caller did not reach a waitable terminal state.")

    def observe_anchor(self, process: subprocess.Popen[bytes]) -> tuple[int, pathlib.Path]:
        control = json.loads(self.fixture.control.read_text())
        anchor = control["anchor"]
        directory = pathlib.Path(control["directory"])

        self.assertEqual(anchor, os.getpgid(anchor))
        self.assertEqual(process.pid, os.getsid(anchor))

        try:
            command_line = pathlib.Path("/proc", str(anchor), "cmdline").read_bytes()
        except FileNotFoundError as error:
            # Only disappearance of the already selected proc entry is a race;
            # missing fixture/control/evidence files must still fail normally.
            raise ProcessLookupError(anchor) from error

        arguments = command_line.split(b"\0")[:-1]

        self.assertEqual([b"bash", b"-c"], arguments[:2])

        self.assertTrue(
            arguments[2].startswith(
                b"\n"
                b"        receipt=$1 parent=$2 budget=$3 timed_program=$4 deadline_signal=$5 grace=$6; shift 6\n"
            )
        )

        self.assertEqual(
            [b"bash", os.fsencode(directory / "status"), str(process.pid).encode(), b"untimed"],
            arguments[3:7]
        )

        self.assertEqual([b"", b""], arguments[8:10])
        ready = directory / "status.ready"

        self.assertTrue(ready.is_file() and not ready.is_symlink())
        self.assertEqual(f"{anchor}\n".encode(), ready.read_bytes())

        return (anchor, directory)

    def rescue(self, process: subprocess.Popen[bytes], admitted: tuple[int, pathlib.Path] | None) -> None:
        # Never reap the session owner before checking an observed held group.
        if process.returncode is not None:
            return

        if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None:
            os.killpg(process.pid, signal.SIGTERM)

            try:
                self.wait_terminal(process, seconds=1)
            except self.failureException:
                os.killpg(process.pid, signal.SIGKILL)
                self.wait_terminal(process, seconds=2)

        if admitted is not None:
            (anchor, directory) = admitted

            try:
                current = self.observe_anchor(process)
            except ProcessLookupError:
                current = None

            if current is not None:
                self.assertEqual(admitted, current)
                os.killpg(anchor, signal.SIGKILL)

            deadline = time.monotonic() + 2

            while time.monotonic() < deadline:
                try:
                    os.killpg(anchor, 0)
                except ProcessLookupError:
                    break

                time.sleep(0.01)
            else:
                raise self.failureException("The admitted held group survived the fixture's bounded rescue.")

            subprocess.run(["/bin/rm", "-rf", "--", str(directory)], check=True)

        process.communicate(timeout=3)

    def test_original_signals_wait_for_the_same_delayed_completion(self) -> None:
        process = self.launch(hold=True)
        admitted = None

        try:
            self.fixture.await_file(self.fixture.observation)
            admitted = self.observe_anchor(process)
            observed = json.loads(self.fixture.observation.read_text())

            process.send_signal(signal.SIGTERM)
            deadline = time.monotonic() + 3

            while time.monotonic() < deadline:
                if (self.root / "signals").exists() and ((self.root / "signals").read_text() == "15\n"):
                    break

                time.sleep(0.01)

            self.assertEqual("15\n", (self.root / "signals").read_text())
            started = time.monotonic()

            while (time.monotonic() - started) < 2.2:
                self.assertIsNone(os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG))
                self.assertTrue(pathlib.Path("/proc", str(observed["pid"])).exists())
                self.assertEqual(admitted, self.observe_anchor(process))
                self.assertFalse((admitted[1] / "status").exists())
                time.sleep(0.02)

            process.send_signal(signal.SIGINT)
            deadline = time.monotonic() + 3

            while (
                ((self.root / "signals").read_text() != "15\n"
                    "2\n") and
                (time.monotonic() < deadline)
            ):
                time.sleep(0.01)

            self.assertEqual("15\n"
                "2\n",
                (self.root / "signals").read_text())

            self.assertFalse((admitted[1] / "status.deadline").exists())
            (self.root / "finish").write_text("finish\n")
            terminal = self.wait_terminal(process)

            self.assertEqual(130, terminal.si_status)
            self.assertEqual("130 130 true\n", (self.root / "outcome").read_text())
            self.assertEqual(b"stdout\0\xff\n", (self.root / "stdout").read_bytes())
            self.assertEqual(b"stderr\0\xfe\n", (self.root / "stderr").read_bytes())
            self.assertEqual("", (self.root / "diagnostic").read_text())
            self.fixture.assert_client_retired()

            with self.assertRaises(ProcessLookupError):
                os.killpg(admitted[0], 0)

            self.assertFalse(admitted[1].exists())
            process.communicate(timeout=3)
            self.assertEqual(130, process.returncode)
        finally:
            self.rescue(process, admitted)

    def test_ordinary_status_and_closed_entry_contract_preserve_provenance(self) -> None:
        for status in (0, 143):
            with self.subTest(status=status):
                process = self.launch(status=status, hold=True)
                admitted = None

                try:
                    self.fixture.await_file(self.fixture.observation)
                    admitted = self.observe_anchor(process)

                    (self.root / "finish").write_text("finish\n")
                    terminal = self.wait_terminal(process)

                    self.assertEqual(status, terminal.si_status)
                    self.assertEqual(f"{status} 0 true\n", (self.root / "outcome").read_text())
                    self.assertEqual(b"stdout\0\xff\n", (self.root / "stdout").read_bytes())
                    self.assertEqual(b"stderr\0\xfe\n", (self.root / "stderr").read_bytes())
                    self.assertEqual("", (self.root / "diagnostic").read_text())
                    self.fixture.assert_client_retired()

                    with self.assertRaises(ProcessLookupError):
                        os.killpg(admitted[0], 0)

                    self.assertFalse(admitted[1].exists())
                    process.communicate(timeout=3)
                    self.assertEqual(status, process.returncode)
                finally:
                    self.rescue(process, admitted)

        for (budget, result) in (("10", "stdio"), ("untimed", "discard")):
            with self.subTest(budget=budget, result=result):
                process = self.launch(budget=budget, result=result)

                try:
                    terminal = self.wait_terminal(process)

                    self.assertEqual(2, terminal.si_status)
                    self.assertEqual("2 0 true\n", (self.root / "outcome").read_text())
                    self.assertFalse(self.fixture.observation.exists())
                    self.assertFalse(self.fixture.control.exists())
                    self.assertEqual(b"", (self.root / "stdout").read_bytes())
                    self.assertEqual(b"", (self.root / "stderr").read_bytes())

                    self.assertEqual(
                        "Cannot own controller: cooperative completion requires untimed stdio.\n",
                        (self.root / "diagnostic").read_text(),
                    )

                    process.communicate(timeout=3)
                    self.assertEqual(2, process.returncode)
                finally:
                    self.rescue(process, None)

    def test_pre_release_cancellation_does_not_dispatch(self) -> None:
        seam = '    if "$ready" && [[ $status == 0 && $cancelled == 0 ]]; then\n'
        source = self.helper.read_text()

        self.assertEqual(1, source.count(seam))

        phase = """    printf 'ready\\n' > "$CONTROLLER_ROOT/pre-release-phase"
    while [[ ! -e "$CONTROLLER_ROOT/pre-release-continue" ]]; do
        if [[ $cancelled != 0 && ! -e "$CONTROLLER_ROOT/pre-release-cancelled" ]]; then
            printf '%s\\n' "$cancelled" > "$CONTROLLER_ROOT/pre-release-cancelled"
        fi
        sleep 0.01
    done
"""

        self.helper.write_text(source.replace(seam, phase + seam, 1))
        process = self.launch(hold=True)
        admitted = None

        try:
            self.fixture.await_file(self.root / "pre-release-phase")
            admitted = self.observe_anchor(process)

            self.assertFalse((admitted[1] / "status.release").exists())
            self.assertFalse(self.fixture.observation.exists())
            process.send_signal(signal.SIGTERM)
            deadline = time.monotonic() + 3

            while time.monotonic() < deadline:
                acknowledgement = self.root / "pre-release-cancelled"

                if acknowledgement.exists() and (acknowledgement.read_text() == "143\n"):
                    break

                time.sleep(0.01)

            self.assertEqual("143\n", (self.root / "pre-release-cancelled").read_text())
            (self.root / "pre-release-continue").write_text("continue\n")
            terminal = self.wait_terminal(process)

            self.assertEqual(143, terminal.si_status)
            self.assertEqual("143 143 true\n", (self.root / "outcome").read_text())
            self.assertFalse(self.fixture.observation.exists())
            control = json.loads(self.fixture.control.read_text())

            self.assertFalse((pathlib.Path(control["directory"]) / "status.release").exists())
            self.fixture.assert_retired(control["anchor"])

            with self.assertRaises(ProcessLookupError):
                os.killpg(control["anchor"], 0)

            self.assertFalse(pathlib.Path(control["directory"]).exists())
            self.assertEqual(b"", (self.root / "stdout").read_bytes())
            self.assertEqual(b"", (self.root / "stderr").read_bytes())
            self.assertEqual("", (self.root / "diagnostic").read_text())
            process.communicate(timeout=3)
            self.assertEqual(143, process.returncode)
        finally:
            self.rescue(process, admitted)

    def test_release_attempt_failure_retains_a_dispatched_controller(self) -> None:
        prefix = (
            'mv() { if [[ "${@: -1}" == */status.release ]]; then '
            'command mv "$@"; return 29; else command mv "$@"; fi; }; export -f mv; '
        )

        process = self.launch(hold=True, prefix=prefix)
        admitted = None

        try:
            self.fixture.await_file(self.fixture.observation)
            admitted = self.observe_anchor(process)
            observed = json.loads(self.fixture.observation.read_text())

            self.wait_terminal(process)
            self.assertTrue(pathlib.Path("/proc", str(observed["pid"])).exists())
            self.assertEqual(29, os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG).si_status)
            self.assertEqual("29 0 false\n", (self.root / "outcome").read_text())
            self.assertTrue((admitted[1] / "status.release").is_file())
            self.assertFalse((admitted[1] / "status").exists())
            self.assertIn("native parent release could not be published", (self.root / "diagnostic").read_text())
            self.assertIn(str(admitted[1]), (self.root / "diagnostic").read_text())
        finally:
            self.rescue(process, admitted)

    def test_untrusted_completion_never_authorizes_controller_kill(self) -> None:
        for phase in ("nul", "publication", "deadline", "deadline-fifo"):
            with self.subTest(phase=phase):
                additions = {}
                prefix = ""

                if phase == "publication":
                    additions["NATIVE_PUBLICATION_FAILURE"] = "status"
                elif phase == "deadline":
                    prefix = (
                        'mv() { if [[ "${@: -1}" == */status ]]; then '
                        'printf "expired\\n" > "${@: -1}.deadline"; return 0; '
                        'else command mv "$@"; fi; }; export -f mv; '
                    )
                else:
                    additions["NATIVE_STATUS_MUTATION"] = phase

                process = self.launch(hold=True, prefix=prefix, additions=additions)
                admitted = None

                try:
                    self.fixture.await_file(self.fixture.observation)
                    admitted = self.observe_anchor(process)

                    (self.root / "finish").write_text("finish\n")
                    terminal = self.wait_terminal(process)

                    self.assertEqual(admitted, self.observe_anchor(process))

                    # silent-defaults: allow-contract -- NUL completion bytes require status 2 and the other untrusted completion phases require status 1; proof=tests/repository/test_inference_native.py::ControllerNativeTests.test_untrusted_completion_never_authorizes_controller_kill
                    expected = 2 if phase == "nul" else 1

                    self.assertEqual(expected, terminal.si_status)
                    self.assertEqual(f"{expected} 0 false\n", (self.root / "outcome").read_text())
                    self.assertIn(str(admitted[1]), (self.root / "diagnostic").read_text())
                    self.assertTrue(pathlib.Path("/proc", str(admitted[0])).exists())

                    if phase.startswith("deadline"):
                        deadline = admitted[1] / "status.deadline"

                        if phase == "deadline":
                            self.assertEqual(b"expired\n", deadline.read_bytes())
                        else:
                            self.assertTrue(deadline.is_fifo())

                        self.assertIn("unexpected deadline receipt", (self.root / "diagnostic").read_text())
                    elif phase == "nul":
                        self.assertEqual(b"0\0\n", (admitted[1] / "status").read_bytes())

                        self.assertIn(
                            "completion receipt must contain one byte-exact status",
                            (self.root / "diagnostic").read_text(),
                        )
                    else:
                        self.assertFalse((admitted[1] / "status").exists())
                        self.assertIn("control publication failed", (self.root / "diagnostic").read_text())

                    self.assertNotIn(b"ignored null byte", (self.root / "stderr").read_bytes())
                finally:
                    self.rescue(process, admitted)


def controller_client() -> int:
    root = pathlib.Path(os.environ["CONTROLLER_ROOT"])
    hold = os.environ["CONTROLLER_HOLD"]

    if hold not in {"0", "1"}:
        raise ValueError("Controller fixture requires an explicit hold selector.")

    observed = {"pid": os.getpid(), "parent": os.getppid()}

    def record_signal(signum: int, _frame: FrameType | None) -> None:
        with (root / "signals").open("a") as target:
            target.write(f"{signum}\n")

    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, record_signal)

    if hold == "1":
        descendant = subprocess.Popen(["/bin/bash", "-c", "trap '' HUP INT TERM; exec sleep 60"])
        observed["descendant"] = descendant.pid
        ignored = sum((1 << (signum - 1)) for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))
        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            fields = dict(
                line.split(":", 1)
                for line in pathlib.Path("/proc", str(descendant.pid), "status").read_text().splitlines()
                if ":" in line
            )

            if (int(fields["SigIgn"].strip(), 16) & ignored) == ignored:
                break

            time.sleep(0.01)
        else:
            raise RuntimeError("The actual descendant did not install all three ignored signal dispositions.")

    pending = pathlib.Path(os.environ["NATIVE_OBSERVATION"]).with_suffix(".pending")

    pending.write_text(json.dumps(observed))
    pending.replace(pathlib.Path(os.environ["NATIVE_OBSERVATION"]))
    os.write(1, b"stdout\0\xff\n")
    os.write(2, b"stderr\0\xfe\n")

    if hold == "1":
        while not (root / "finish").is_file():
            time.sleep(0.01)

    return int(os.environ["NATIVE_STATUS"])


def native_client():
    """Model a finite native status, resistant group member or output-only EOF."""
    observation = pathlib.Path(os.environ["NATIVE_OBSERVATION"])
    behavior = os.environ["NATIVE_BEHAVIOR"]

    observed = {
        "pid": os.getpid(),
        "parent": os.getppid(),
        "sigint_ignored": signal.getsignal(signal.SIGINT) == signal.SIG_IGN,
        "sigterm_ignored": signal.getsignal(signal.SIGTERM) == signal.SIG_IGN,
        "sighup_ignored": signal.getsignal(signal.SIGHUP) == signal.SIG_IGN,
        "stdin_eof": os.read(0, 1) == b"",
    }

    if behavior in {"resistant", "held-descendant", "stream-live", "blocked-output", "original-signals"}:
        descendant = subprocess.Popen(["/bin/bash", "-c", "trap '' HUP INT TERM; exec sleep 60"])
        observed["descendant"] = descendant.pid

    observation.with_suffix(".pending").write_text(json.dumps(observed))
    observation.with_suffix(".pending").replace(observation)

    if behavior in {"stream-live", "stream-finite"}:
        os.write(1, b"stdout\0\r\n")
        os.write(2, b"stderr\0\r\n")

    if behavior == "stream-live":
        time.sleep(60)

    if behavior == "stream-large":
        stream_bytes = bytes(range(256)) * 32769

        sys.stdout.buffer.write(stream_bytes)
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(stream_bytes)
        sys.stderr.buffer.flush()

    if behavior == "blocked-output":
        stream = os.environ["NATIVE_BLOCK_STREAM"]

        if stream == "stdout":
            sys.stdout.buffer.write(b"x" * 8388609)
            sys.stdout.buffer.flush()
        elif stream == "stderr":
            sys.stderr.buffer.write(b"x" * 8388609)
            sys.stderr.buffer.flush()
        else:
            raise ValueError("Blocked-output fixture requires explicit stdout or stderr")

        (observation.parent / "write-complete").write_text("finished")

    if behavior == "original-signals":

        def record_signal(signum, _frame):
            with (observation.parent / "signal-observed").open("a") as marker:
                marker.write(signal.Signals(signum).name.removeprefix("SIG") + "\n")

        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, record_signal)

        ignored = sum((1 << (signum - 1)) for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))
        descendant_status = pathlib.Path("/proc", str(descendant.pid), "status")
        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            fields = dict(line.split(":", 1) for line in descendant_status.read_text().splitlines() if ":" in line)

            if (int(fields["SigIgn"].strip(), 16) & ignored) == ignored:
                break

            time.sleep(0.01)
        else:
            raise RuntimeError("The actual resistant descendant did not ignore HUP, INT and TERM before readiness.")

        (observation.parent / "container-handlers-ready").write_text("ready\n")
        time.sleep(60)

    if behavior == "resistant":
        signal.signal(signal.SIGTERM, lambda *_: (observation.parent / "term-observed").write_text("TERM\n"))
        time.sleep(60)

    if behavior == "late-success":
        received_term = False

        def accept_deadline(_signum, _frame):
            nonlocal received_term
            received_term = True

        signal.signal(signal.SIGTERM, accept_deadline)

        while not received_term:
            time.sleep(0.01)

        (observation.parent / "late-success-returned").write_text("completed after TERM\n")

    if behavior == "slow-success":
        time.sleep(0.4)

    if behavior == "closed-output":
        os.close(1)
        os.close(2)
        (observation.parent / "outputs-closed").write_text("closed")
        time.sleep(0.25)

    return int(os.environ["NATIVE_STATUS"])


if __name__ == "__main__":
    if sys.argv[1:] == ["controller-client"]:
        raise SystemExit(controller_client())

    if sys.argv[1:] == ["native-client"]:
        raise SystemExit(native_client())

    unittest.main()
