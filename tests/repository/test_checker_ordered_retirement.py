"""Test dependency ordering of the real checker owner without an engine."""

from tools.container_guard import require_container

require_container()

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests.repository.quality.sources import ROOT


class OrderedRetirementTests(unittest.TestCase):
    def exercise(self, retirement_fault: str = "", *, primary: int = 0) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Return the operation result and the exact sequence of removal attempts."""

        with tempfile.TemporaryDirectory() as temporary:
            directory = pathlib.Path(temporary)

            script = r'''set -eu
root=$1
source "$root/host/tools/container_operation.sh"
mkdir -p "$2"
operation_begin --host "$2"
printf '%s\n' "$operation_directory" > "$2/private-path"
operation_engine_enabled=true
engine=(operation_teardown)
docker_client_directory=$operation_directory/client
mkdir "$docker_client_directory"
ordered_container_retirement=true
worker=$(printf 'a%.0s' {1..64})
relay=$(printf 'b%.0s' {1..64})
gateway=$(printf 'c%.0s' {1..64})
unknown=$(printf 'd%.0s' {1..64})
operation_retire_order=("$worker" "$relay" "$gateway")
operation_teardown() {
  case "$1" in
    ps)
      if [[ "$*" == *"label="* ]]; then
        if [[ $RETIREMENT_FAULT == list-failure ]]; then echo private-cause >&2; return 27; fi
        for id in "$gateway" "$worker" "$relay" "$unknown"; do
          if [[ $RETIREMENT_FAULT == *incomplete && $id == "$relay" ]]; then continue; fi
          [[ ! -e "$operation_directory/$id" ]] || printf '%s\n' "$id"
        done
      else
        id=${*: -1}; id=${id#id=}
        if [[ $RETIREMENT_FAULT == cancelled-lookup ]]; then inference_cancellation_status=143; return 143; fi
        if [[ $RETIREMENT_FAULT == lookup-failed && $id == "$relay" ]]; then return 23; fi
        [[ ! -e "$operation_directory/$id" ]] || printf '%s\n' "$id"
      fi ;;
    rm)
      id=${*: -1}
      printf '%s\n' "${id:0:1}" >> "$CALLS"
      if [[ $RETIREMENT_FAULT == shell-exit ]]; then exit 143; fi
      if [[ $RETIREMENT_FAULT == failed-client ]]; then return 23; fi
      [[ "$id" != "$relay" || $RETIREMENT_FAULT != relay-failure ]] || return 1
      if [[ $id == "$relay" && $RETIREMENT_FAULT == false-success ]]; then return 0; fi
      rm -f "$operation_directory/$id" ;;
  esac
}
operation_read() { shift 2; operation_teardown "$@"; }
operation_metadata() {
  local receipt=$1; shift
  if [[ $1 == create ]]; then
    inference_dispatch_attempted=true
    printf '%s\n' "${!#}" > "$receipt"
    cp -- "$receipt" "$5"  # --cidfile
    touch "$operation_directory/${!#}"
  elif [[ $1 == inspect ]]; then
    printf '%s\n' "${operation_label#*=}" > "$receipt"
    if [[ $RETIREMENT_FAULT == conflicting-owner ]]; then printf 'another-owner\n' >> "$receipt"; fi
  else
    operation_teardown "$@" > "$receipt"
  fi
}
inference_native() {
  inference_diagnostic= inference_dispatch_attempted=true
  shift 3
  "$@"
}
docker_client_cleanup() { :; }
for id in "$gateway" "$worker" "$relay"; do operation_create "$id"; done
case $RETIREMENT_FAULT in
  pending) create_pending=true ;;
  prior-effect) operation_call --effect 'unconfirmed change' 30 stdio true; operation_remove "$worker" ;;
  shell-exit|failed-client|cancelled-lookup) operation_remove "$worker" ;;
  repeated-id) operation_create "$worker" ;;
  reappeared) operation_remove "$worker"; touch "$operation_directory/$worker" ;;
  reused) operation_remove "$worker"; operation_create "$worker" ;;
  unordered-incomplete) ordered_container_retirement=false ;;
  external-cleanup)
    ordered_container_retirement=false
    rm "$operation_directory/$worker" "$operation_directory/$relay" "$operation_directory/$gateway" ;;
  unexpected) touch "$operation_directory/$unknown" ;;
esac
operation_exit "$PRIMARY"
'''

            env = os.environ | {
                "CALLS": str(directory / "removal_attempts"),
                "RETIREMENT_FAULT": retirement_fault,
                "PRIMARY": str(primary),
            }

            completed_process = subprocess.run(
                ["bash", "-c", script, "bash", str(ROOT), str(directory / "operation")],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )

            private_path_record = directory / 'operation/private-path'

            if private_path_record.exists():
                self.addCleanup(
                    shutil.rmtree,
                    pathlib.Path(private_path_record.read_text().strip()),
                    ignore_errors=True
                )

            removal_attempts = []

            if (directory / "removal_attempts").exists():
                removal_attempts = (directory / "removal_attempts").read_text().splitlines()

            return (completed_process, removal_attempts)

    def test_removes_in_dependency_order(self) -> None:
        (retirement_run, removal_attempts) = self.exercise()

        self.assertEqual(0, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b", "c"], removal_attempts)

    def test_unconfirmed_relay_removal_keeps_gateway_and_identifies_the_cause(self) -> None:
        """A successful rm still needs an independent observation of absence."""

        for (retirement_fault, explanation) in (("false-success", "nonempty"), ("lookup-failed", "lookup failed with status 23")):
            with self.subTest(failure=retirement_fault):
                (retirement_run, removal_attempts) = self.exercise(retirement_fault)

                self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
                self.assertEqual(["a", "b"], removal_attempts)
                self.assertIn(explanation, retirement_run.stderr)

    def test_conflicting_owner_output_cannot_authorize_removal(self) -> None:
        """The expected first line alone cannot establish exclusive ownership."""
        (retirement_run, removal_attempts) = self.exercise("conflicting-owner")

        self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual([], removal_attempts)
        self.assertIn("owner", retirement_run.stderr)
        self.assertNotIn("another-owner", retirement_run.stderr)

    def test_failed_relay_keeps_gateway(self) -> None:
        (retirement_run, removal_attempts) = self.exercise("relay-failure")

        self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b"], removal_attempts)

    def test_delivery_can_release_attachments_before_its_named_volumes(self) -> None:
        """An unordered owner can finish after releasing its own attachments."""
        (retirement_run, removal_attempts) = self.exercise("external-cleanup")

        self.assertEqual(0, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual([], removal_attempts)

    def test_inventory_failure_keeps_private_cause_off_the_terminal(self) -> None:
        """Report how to find the failed inventory without echoing Docker stderr."""
        (retirement_run, removal_attempts) = self.exercise("list-failure")

        self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual([], removal_attempts)
        self.assertIn("status 27", retirement_run.stderr)
        self.assertIn("containers.stderr", retirement_run.stderr)
        self.assertNotIn("private-cause", retirement_run.stderr)

    def test_unsettled_effects_and_ambiguous_inventories_block_further_removal(self) -> None:
        """After an uncertain removal or a repeated ID, stop before another removal."""

        for (retirement_fault, expected_operation_status, expected_removals) in (
            ("unexpected", 2, []),
            ("pending", 2, []),
            ("prior-effect", 2, []),
            ("repeated-id", 2, []),
            ("incomplete", 2, []),
            ("unordered-incomplete", 2, []),
            ("shell-exit", 143, ["a"]),
            ("failed-client", 23, ["a"]),
            ("cancelled-lookup", 143, ["a"]),
            ("reappeared", 2, ["a"]),
            ("reused", 2, ["a"]),
        ):
            with self.subTest(retirement_fault=retirement_fault):
                (retirement_run, removal_attempts) = self.exercise(retirement_fault)

                self.assertEqual(expected_operation_status, retirement_run.returncode, msg=retirement_run.stderr)
                self.assertEqual(expected_removals, removal_attempts)

    def test_primary_failure_is_not_replaced_by_cleanup_failure(self) -> None:
        (retirement_run, removal_attempts) = self.exercise("relay-failure", primary=23)

        self.assertEqual(23, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b"], removal_attempts)


if __name__ == "__main__":
    unittest.main()
