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
    def exercise(self, fail, *, unexpected=False, pending=False, primary=0):
        with tempfile.TemporaryDirectory() as temporary:
            directory = pathlib.Path(temporary)

            script = r'''set -eu
root=$1
source "$root/host/tools/container_operation.sh"
mkdir -p "$2"
operation_begin --host "$2"
printf '%s\n' "$operation_directory" > "$2/private-path"
operation_engine_enabled=true
engine=(fixture-engine)
docker_client_directory=$operation_directory/client
mkdir "$docker_client_directory"
create_pending=$PENDING
ordered_container_retirement=true
worker=$(printf 'a%.0s' {1..64})
relay=$(printf 'b%.0s' {1..64})
gateway=$(printf 'c%.0s' {1..64})
unknown=$(printf 'd%.0s' {1..64})
operation_retire_order=("$worker" "$relay" "$gateway")
operation_created_containers=("$worker" "$relay" "$gateway")
container_sequence=3
for index in "${!operation_created_containers[@]}"; do
  identifier=${operation_created_containers[$index]}
  operation_removal_state[$identifier]=pending
  printf '%s\n' "$identifier" > "$operation_directory/container-$((index + 1)).cid"
done
operation_teardown() {
  case "$1" in
    ps)
      if [[ "$*" == *"label="* ]]; then
        for id in "$gateway" "$worker" "$relay" "$unknown"; do [[ ! -e "$operation_directory/$id" ]] || printf '%s\n' "$id"; done
      else
        id=${*: -1}; id=${id#id=}
        [[ ! -e "$operation_directory/$id" ]] || printf '%s\n' "$id"
      fi ;;
    rm)
      id=${*: -1}
      printf '%s\n' "${id:0:1}" >> "$CALLS"
      [[ "$id" != "$relay" || "$FAIL" != yes ]] || return 1
      rm -f "$operation_directory/$id" ;;
  esac
}
operation_metadata() {
  local receipt=$1; shift
  if [[ $1 == inspect ]]; then
    printf '%s\n' "${operation_label#*=}" > "$receipt"
  else
    operation_teardown "$@" > "$receipt"
  fi
}
operation_call() {
  shift 3
  shift
  operation_teardown "$@"
}
docker_client_cleanup() { :; }
touch "$operation_directory/$worker" "$operation_directory/$relay" "$operation_directory/$gateway"
if [[ $UNEXPECTED == yes ]]; then touch "$operation_directory/$unknown"; fi
operation_exit "$PRIMARY"
'''

            fail_text = "no"
            unexpected_text = "no"
            pending_text = "false"

            if fail:
                fail_text = "yes"

            if unexpected:
                unexpected_text = "yes"

            if pending:
                pending_text = "true"

            env = os.environ | {
                "CALLS": str(directory / "calls"),
                "FAIL": fail_text,
                "UNEXPECTED": unexpected_text,
                "PENDING": pending_text,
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

            calls = []

            if (directory / "calls").exists():
                calls = (directory / "calls").read_text().splitlines()

            return (completed_process, calls)

    def test_removes_in_dependency_order(self):
        (retirement_run, calls) = self.exercise(False)

        self.assertEqual(0, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b", "c"], calls)

    def test_failed_relay_keeps_gateway(self):
        (retirement_run, calls) = self.exercise(True)

        self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b"], calls)

    def test_unknown_container_or_unconfirmed_create_preserves_everything(self):
        for options in ({"unexpected": True}, {"pending": True}):
            with self.subTest(options=options):
                (retirement_run, calls) = self.exercise(False, **options)

                self.assertEqual(2, retirement_run.returncode, msg=retirement_run.stderr)
                self.assertEqual([], calls)

    def test_primary_failure_is_not_replaced_by_cleanup_failure(self):
        (retirement_run, calls) = self.exercise(True, primary=23)

        self.assertEqual(23, retirement_run.returncode, msg=retirement_run.stderr)
        self.assertEqual(["a", "b"], calls)


if __name__ == "__main__":
    unittest.main()
