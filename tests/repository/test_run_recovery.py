"""Abandoned wrappers close only with complete current borrower evidence."""

import json
import ctypes
import os
import signal
import time
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from contextlib import suppress

from tools.container_guard import require_container

require_container()

from hub import image_build, image_retirement, run_recovery, work  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- Container admission.


class RunRecoveryTests(unittest.TestCase):
    """Preserve original uncertainty, raw evidence and live ownership."""

    def setUp(self) -> None:
        self.endpoint = 'unix:///selected.sock'

        self.interrupt(operation_name='build', output_name='images.json')

    def interrupt(self, *, operation_name: str, output_name: str, profile_name: str = 'fixture') -> None:
        """Pair the interrupted operation with the exact recovery request made by the shell."""

        self.checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.original = self.allocate(operation_name=operation_name, output_name=output_name, profile_name=profile_name)
        self.recovery = self.allocate(operation_name='reconcile', output_name='reconciliation.json', profile_name=self.original.name)

    def allocate(self, *, operation_name: str, output_name: str, profile_name: str = 'fixture') -> Path:
        """Allocate a real operation on the selected test engine."""

        return work.allocate_run(
            self.checkout,
            operation_name,
            {'engine': self.endpoint, 'profile': profile_name, 'dependencies': []},
            output_name,
        )

    def abandon(self) -> Path:
        return work.abandon_run(
            self.checkout,
            self.original,
            engine_endpoint=self.endpoint,
            recovery_run=self.recovery,
        )

    def reconcile(self) -> Path:
        """Reconcile the selected wrapper using the fixture's engine observations."""

        return run_recovery.reconcile(
            recovery_run=self.recovery,
            checkout_root=self.checkout,
            engine_endpoint=self.endpoint,
            run_name=self.original.name,
        )

    def test_recovery_unblocks_retirement_without_claiming_a_prune_or_package_check(self) -> None:
        """A lost client cannot certify cached artifacts or a completed prune."""
        for interrupted_operation in ('cache-gc', 'check'):
            with self.subTest(operation=interrupted_operation):
                self.interrupt(operation_name=interrupted_operation, output_name='result.json')

                with self.assertRaisesRegex(RuntimeError, 'unfinished'):
                    work.require_settled_engine_runs(self.checkout, self.endpoint, retirement_run=self.recovery)

                failed_run = self.abandon()

                self.assertEqual('unknown', work.read_record(failed_run / 'result.json')['original_effect_outcome'])
                self.assertEqual([], work.successful_requests(self.checkout))
                work.require_settled_engine_runs(self.checkout, self.endpoint, retirement_run=self.recovery)

        self.interrupt(operation_name='acquire', output_name='result.json')

        with self.assertRaisesRegex(ValueError, 'Cannot reconcile'):
            self.abandon()

    def test_abandoned_build_keeps_admitted_image_for_retirement_only(self) -> None:
        """Interruption after admission grants cleanup authority but never deployment approval."""
        inputs = self.original / 'inputs'
        image_id = 'sha256:' + 'a' * 64
        tag = 'fixture:local'
        work.write_record(inputs / 'build-execution.json', {'target': {'fixture': {'tags': [tag]}}})
        (inputs / 'image-observed').write_text(image_id + '\n')
        (inputs / 'candidate.id').write_text(image_id + '\n')
        (inputs / 'image-digests.before.jsonl').write_text('')
        work.write_record(inputs / 'image-digests.observed.json', [])
        image_build.main(['admit', str(self.original), 'fixture'])
        closed = self.abandon()
        result = work.read_record(closed / 'images.json')

        self.assertEqual('failure', result['outcome'])
        self.assertEqual('unknown', result['original_effect_outcome'])
        self.assertNotIn('images', result)
        settled_runs = work.require_settled_engine_runs(self.checkout, self.endpoint, retirement_run=self.recovery)
        output_claims = image_retirement.image_claims(*settled_runs, self.endpoint)
        eligible_aliases = image_retirement.retirement_inventory(image_id, output_claims, {'fixture'})

        self.assertEqual({image_id: [tag]}, eligible_aliases)

    def test_deployment_recovery_requires_same_up_profile_and_engine(self) -> None:
        """Only the matching native retry may recover an earlier deployment."""
        original = self.allocate(operation_name='deployment', output_name='deployment.json', profile_name='fixture/up')

        for different_profile in ('other/up', 'fixture/down'):
            retry = self.allocate(operation_name='deployment', output_name='deployment.json', profile_name=different_profile)

            with self.assertRaisesRegex(ValueError, 'exact engine'):
                work.abandon_run(self.checkout, original, engine_endpoint=self.endpoint, recovery_run=retry)

        retry = self.allocate(operation_name='deployment', output_name='deployment.json', profile_name='fixture/up')
        closed = work.abandon_run(self.checkout, original, engine_endpoint=self.endpoint, recovery_run=retry)

        self.assertEqual('unknown', work.read_record(closed / 'deployment.json')['original_effect_outcome'])

    def test_build_retry_needs_admission_and_exact_scope(self) -> None:
        """A candidate ID alone never establishes ownership or a settled load."""
        retry = self.allocate(operation_name='build', output_name='images.json')
        image_id = 'sha256:' + 'a' * 64
        (self.original / 'inputs/candidate.id').write_text(image_id + '\n')
        request_path = self.original / 'inputs/request.json'
        original = work.read_record(request_path)
        admitted = original | {'temporary_images': [{'id': image_id, 'tag': 'fixture:local'}]}

        for request in (original, admitted | {'profile': 'other'}, admitted | {'engine': 'unix:///other.sock'}):
            work.write_record(request_path, request)
            self.assertEqual([], work.pending_retries(retry))
            with self.assertRaisesRegex(ValueError, 'exact engine'):
                work.abandon_run(self.checkout, self.original, engine_endpoint=self.endpoint, recovery_run=retry)

        work.write_record(request_path, admitted)
        self.assertEqual([self.original.name], work.pending_retries(retry))
        work.write_record(request_path, original | {'temporary_images': [{'id': 'incomplete'}]})

        with self.assertRaisesRegex(ValueError, 'malformed image ownership'):
            work.pending_retries(retry)

        with self.assertRaisesRegex(ValueError, 'malformed image ownership'):
            work.abandon_run(self.checkout, self.original, engine_endpoint=self.endpoint, recovery_run=retry)

        self.assertTrue(self.original.exists())

    def test_retry_requires_an_active_recovery_owner(self) -> None:
        """A stale retry path cannot authorize borrower probes."""
        impostor = self.checkout / 'elsewhere' / self.original.name

        with self.assertRaisesRegex(ValueError, 'expected an unfinished run'):
            work.pending_retries(impostor)

        closed = self.abandon()

        for stale in (self.original, closed):
            with self.assertRaisesRegex(ValueError, 'expected an unfinished run'):
                work.pending_retries(stale)

    def test_manual_recovery_requires_its_named_target_and_an_unfinished_owner(self) -> None:
        """Neither a different target nor a completed recovery can close this run."""
        unselected_run = self.allocate(operation_name='test', output_name='tests.json')

        with self.assertRaisesRegex(ValueError, self.original.name):
            work.abandon_run(self.checkout, unselected_run, engine_endpoint=self.endpoint, recovery_run=self.recovery)

        work.write_record(self.recovery / 'reconciliation.json', {'outcome': 'failure', 'completed_at': datetime.now(UTC).isoformat()})

        with self.assertRaisesRegex(ValueError, 'terminal result'):
            self.abandon()

        self.assertTrue(self.original.is_dir())
        self.assertTrue(unselected_run.is_dir())

    def test_recovery_cli_preserves_unknown_result_while_unrelated_client_runs(self) -> None:
        """A partial domain result survives without becoming admitted image output."""
        original_bytes = b'{"images":[{"id":"partial"}],"compose_completed":true}\n'

        (self.original / 'images.json').write_bytes(original_bytes)

        for receipt_name in ('container-ids', 'container-ids-after', 'containers.jsonl'):
            (self.recovery / 'inputs' / receipt_name).write_text('')

        unrelated_root = self.checkout / 'unrelated'

        unrelated_root.mkdir()
        unrelated_ready = unrelated_root / 'ready'

        unrelated_client = subprocess.Popen(
            [sys.executable, '-B', str(Path(__file__).resolve()), '--unrelated-client', str(unrelated_ready)],
            cwd=unrelated_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        try:
            deadline = time.monotonic() + 5

            while not unrelated_ready.exists():
                self.assertIsNone(unrelated_client.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)

            recovered = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed CLI and owned fixture.
                [
                    sys.executable,
                    '-B',
                    str(ROOT / 'host/hub/run_recovery.py'),
                    str(self.recovery),
                    str(self.checkout),
                    self.endpoint,
                    self.original.name,
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

            self.assertIsNone(unrelated_client.poll())
        finally:
            unrelated_client.terminate()
            unrelated_client.wait(timeout=5)

        self.assertEqual(0, recovered.returncode, recovered.stderr)
        published = Path(recovered.stdout.strip())
        result = work.read_record(published / 'images.json')

        self.assertEqual('abandoned', result['wrapper_state'])
        self.assertIsNone(result['original_exit_status'])
        self.assertEqual('unknown', result['original_effect_outcome'])
        self.assertNotIn('exit_status', result)
        self.assertNotIn('images', result)
        self.assertEqual(original_bytes, (published / result['original_output']).read_bytes())
        self.assertEqual(self.recovery.name, result['recovery_run'])
        proof = work.read_record(self.recovery / 'reconciliation.json')

        self.assertEqual('exclusive-checkout-lease', proof['owner_exclusion'])
        self.assertNotIn('native_clients_absent', proof)
        work.complete_run(self.checkout, self.recovery, None, 'success')
        work.require_settled_engine_runs(self.checkout, self.endpoint)
        retained = work.run_snapshot(self.checkout / 'tmp')[0][published.name]

        self.assertEqual(set(), work.unretired_image_facts(retained))

    def test_recover_qualification_only_after_the_last_probe_retires(self) -> None:
        """A credential-only probe can own the run without mounting its inputs."""
        self.interrupt(operation_name='inspection', output_name='deployment.json', profile_name='local/qualify')
        evidence = self.recovery / 'inputs'
        probe_id = 'e' * 64
        owner = {'org.nmr-provider-tools.operation': f'temporary.{self.original.name}'}

        for receipt in ('container-ids', 'container-ids-after'):
            (evidence / receipt).write_text(probe_id + '\n')

        work.write_record(evidence / 'containers.jsonl', {'Id': probe_id, 'Labels': owner, 'Mounts': []})

        with self.assertRaisesRegex(RuntimeError, 'still labels'):
            self.reconcile()

        for receipt in ('container-ids', 'container-ids-after', 'containers.jsonl'):
            (evidence / receipt).write_text('')

        closed = self.reconcile()

        outcome = work.read_record(closed / 'deployment.json')

        self.assertEqual('unknown', outcome['original_effect_outcome'])
        self.assertIsNone(outcome['original_exit_status'])
        self.assertNotIn('admitted', outcome)
        self.interrupt(operation_name='inspection', output_name='deployment.json', profile_name='local/status')

        with self.assertRaisesRegex(ValueError, 'Cannot reconcile'):
            self.abandon()

    def test_test_wrapper_recovery_preserves_uncertainty_and_input_capture(self) -> None:
        """A dead test wrapper can retire without inventing a test result."""
        self.interrupt(operation_name='test', output_name='result.json')

        (self.original / 'inputs/suite.py').write_text('retained failed test input')

        for receipt_name in ('container-ids', 'container-ids-after', 'containers.jsonl'):
            (self.recovery / 'inputs' / receipt_name).write_text('')

        closed = self.reconcile()

        outcome = work.read_record(closed / 'result.json')

        self.assertEqual('abandoned', outcome['wrapper_state'])
        self.assertIsNone(outcome['original_exit_status'])
        self.assertEqual('unknown', outcome['original_effect_outcome'])
        self.assertNotIn('exit_status', outcome)
        self.assertEqual('retained failed test input', (closed / 'inputs/suite.py').read_text())

    def test_preservation_retries_without_replacing_original_bytes(self) -> None:
        """A failed publication can retry after its exact raw output was preserved."""
        original_bytes = b'{"partly-written":'

        original_output = self.original / 'images.json'
        preserved_output = self.original / 'inputs/abandoned-output.json'

        original_output.write_bytes(original_bytes)

        with patch('hub.work.write_record', side_effect=OSError('publication fault')):
            with self.assertRaisesRegex(OSError, 'publication fault'):
                self.abandon()

        self.assertEqual(original_bytes, original_output.read_bytes())
        original_output.write_bytes(b'changed')

        with self.assertRaisesRegex(ValueError, 'differs'):
            self.abandon()

        self.assertEqual(b'changed', original_output.read_bytes())
        self.assertEqual(original_bytes, preserved_output.read_bytes())
        original_output.unlink()

        with self.assertRaisesRegex(ValueError, 'missing original'):
            self.abandon()

        original_output.write_bytes(original_bytes)

        published = self.abandon()

        self.assertEqual(original_bytes, (published / 'inputs/abandoned-output.json').read_bytes())

    def test_dependencies_known_result_engine_mismatch_and_collision_refuse_abandonment(self) -> None:
        """Recovery cannot overwrite a real result or drop another owner's dependency."""
        consumer = self.allocate(operation_name='test', output_name='tests.json')
        request = work.read_record(consumer / 'inputs/request.json')

        work.write_record(consumer / 'inputs/request.json', request | {'dependencies': [self.original.name]})

        with self.assertRaisesRegex(RuntimeError, 'depends on it'):
            self.abandon()

        work.write_record(consumer / 'inputs/request.json', request)

        original_request = work.read_record(self.original / 'inputs/request.json')

        work.write_record(self.original / 'inputs/request.json', original_request | {'dependencies': [consumer.name]})

        with self.assertRaisesRegex(RuntimeError, 'still borrows'):
            self.abandon()

        work.write_record(self.original / 'inputs/request.json', original_request)

        with self.assertRaisesRegex(ValueError, 'exact engine'):
            work.abandon_run(
                self.checkout,
                self.original,
                engine_endpoint='unix:///other.sock',
                recovery_run=self.recovery
            )

        work.write_record(
            self.original / 'images.json',
            {'outcome': 'failure', 'completed_at': datetime.now(UTC).isoformat()}
        )

        with self.assertRaisesRegex(ValueError, 'already has a terminal result'):
            self.abandon()

        (self.original / 'images.json').unlink()

        collision = self.original.with_name(self.original.name.removesuffix('.in-progress') + '.failed')

        (collision / 'inputs').mkdir(parents=True)
        (collision / 'logs').mkdir()
        work.write_record(collision / 'inputs/request.json', work.read_record(self.original / 'inputs/request.json'))

        work.write_record(
            collision / 'images.json',
            {'outcome': 'failure', 'completed_at': datetime.now(UTC).isoformat()}
        )

        with self.assertRaises(FileExistsError):
            self.abandon()

        self.assertTrue(self.original.is_dir())
        self.assertFalse((self.original / 'images.json').exists())

    def test_unsafe_partial_output_is_never_replaced(self) -> None:
        """A symlink, FIFO or oversized output stops recovery."""
        partial_output = self.original / 'images.json'
        outside = self.checkout / 'outside'

        outside.write_text('private source')
        partial_output.symlink_to(outside)

        with self.assertRaises(OSError):
            self.abandon()

        self.assertEqual('private source', outside.read_text())
        partial_output.unlink()
        os.mkfifo(partial_output)

        with self.assertRaisesRegex(ValueError, 'regular file'):
            self.abandon()

        partial_output.unlink()

        for oversized_output in (self.recovery / 'reconciliation.json', partial_output):
            oversized_output.write_bytes(b' ' * 1048577)

            with self.assertRaisesRegex(ValueError, '1048577.*1048576'):
                self.abandon()

            self.assertTrue(self.original.is_dir())
            oversized_output.unlink()

    def test_input_borrowers_include_parent_mounts_children_aliases_and_labels(self) -> None:
        """Any container mount exposing the old inputs keeps their wrapper open."""
        container_id = 'a' * 64
        alias = self.checkout / 'input-alias'

        alias.symlink_to(self.original / 'inputs', target_is_directory=True)
        base = {'Id': container_id, 'Labels': {}, 'Mounts': []}

        for source in (self.checkout, self.original / 'inputs', self.original / 'inputs/child', alias):
            with self.subTest(source=source):
                observed = base | {'Mounts': [{'Source': str(source)}]}

                with self.assertRaisesRegex(RuntimeError, 'still mounts'):
                    run_recovery.require_no_input_borrowers(
                        run_directory=self.original,
                        inventory=container_id + '\n',
                        observations=json.dumps(observed),
                    )

        with self.assertRaisesRegex(RuntimeError, 'still labels'):
            run_recovery.require_no_input_borrowers(
                run_directory=self.original,
                inventory=container_id + '\n',
                observations=json.dumps(base | {'Labels': {'fixture': self.original.name}}),
            )

        run_recovery.require_no_input_borrowers(
            run_directory=self.original,
            inventory=container_id + '\n',
            observations=json.dumps(base | {'Mounts': [{'Source': '/unrelated'}, {'Source': ''}]}),
        )

    def test_compose_provenance_is_not_a_mount_and_duplicate_inventory_is_incomplete(self) -> None:
        """Descriptive labels cannot retain inputs; duplicate IDs cannot prove coverage."""
        identifier = 'a' * 64

        observed = {
            'Id': identifier,
            'Mounts': [],
            'Labels': {'com.docker.compose.project.config_files': str(self.original / 'inputs/images.override.json')},
        }

        run_recovery.require_no_input_borrowers(
            run_directory=self.original,
            inventory=identifier + '\n',
            observations=json.dumps(observed)
        )

        with self.assertRaisesRegex(ValueError, 'complete engine inventory'):
            run_recovery.require_no_input_borrowers(
                run_directory=self.original,
                inventory=(identifier + '\n') * 2,
                observations=json.dumps(observed)
            )

    def test_incomplete_or_changed_container_evidence_refuses_publication(self) -> None:
        """Partial inspect output and a changing inventory cannot prove no borrowers."""

        with self.assertRaisesRegex(ValueError, 'complete engine inventory'):
            run_recovery.require_no_input_borrowers(
                run_directory=self.original,
                inventory='a' * 64 + '\n',
                observations='',
            )

        with self.assertRaisesRegex(ValueError, 'incomplete ID'):
            run_recovery.require_no_input_borrowers(run_directory=self.original, inventory='truncated', observations='')

        container_id = 'b' * 64
        recovery_inputs = self.recovery / 'inputs'

        (recovery_inputs / 'container-ids').write_text(container_id + '\n')
        work.write_record(recovery_inputs / 'containers.jsonl', {'Id': container_id, 'Labels': {}, 'Mounts': []})

        for final_inventory in ('a' * 64 + '\n', (container_id + '\n') * 2):
            (recovery_inputs / 'container-ids-after').write_text(final_inventory)

            with self.assertRaisesRegex(RuntimeError, 'changed during inspection'):
                self.reconcile()

            self.assertTrue(self.original.is_dir())

    def test_native_client_lease_survives_wrapper_death(self) -> None:
        """Only retirement of the inherited native owner permits recovery."""
        self.native_lease_witness(kill_wrapper=True)

    def test_native_client_lease_releases_after_normal_owner_retirement(self) -> None:
        """Normal completion releases the existing checkout lease without a scan."""
        self.native_lease_witness(kill_wrapper=False)

    def native_lease_witness(self, *, kill_wrapper: bool) -> None:
        """Exercise inherited lease ownership through the actual native anchor."""
        ready = self.checkout / 'native-ready.json'
        release = self.checkout / 'native-release'
        finished = self.checkout / 'native-finished'
        stderr_path = self.checkout / 'native-stderr'

        wrapper_program = """
set -eu
source "$1/image_lifecycle.sh"
source "$1/inference_native.sh"
image_lifecycle_lock shared "$2"
inference_native 'native lease witness' untimed stdio "$3" -B "$4" "$2" "$5" "$6" "$7"
"""

        with stderr_path.open('w') as stderr:
            wrapper = subprocess.Popen(
                [
                    'bash',
                    '-c',
                    wrapper_program,
                    'native-lease-witness',
                    str(ROOT / 'host/tools'),
                    str(self.checkout),
                    sys.executable,
                    str(Path(__file__).resolve()),
                    str(ready),
                    str(release),
                    str(finished),
                ],
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                start_new_session=True,
            )

            observed = None
            anchor_retired = False

            try:
                deadline = time.monotonic() + 10

                while not ready.exists():
                    self.assertIsNone(wrapper.poll(), stderr_path.read_text())
                    self.assertLess(time.monotonic(), deadline, stderr_path.read_text())
                    time.sleep(0.01)

                observed = json.loads(ready.read_text())

                self.assertGreater(observed['closed_checkout_fds'], 0)
                self.assert_recovery_lease_blocked()

                if kill_wrapper:
                    wrapper.kill()
                    wrapper.wait(timeout=5)
                    self.assert_recovery_lease_blocked()

                release.touch()

                if kill_wrapper:
                    deadline = time.monotonic() + 5

                    while not finished.exists():
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)

                    # The child closed its lease FD; the original native anchor
                    # still owns retirement after its wrapper has died.
                    self.assert_recovery_lease_blocked()

                    os.killpg(observed['anchor'], signal.SIGKILL)
                    anchor_retired = True
                else:
                    wrapper_status = wrapper.wait(timeout=10)
                    anchor_retired = (wrapper_status == 0)

                    self.assertEqual(0, wrapper_status, stderr_path.read_text())

                available = subprocess.run(
                    ['flock', '--exclusive', '--wait', '5', str(self.checkout), 'true'],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

                self.assertEqual(0, available.returncode, available.stderr)
            finally:
                release.touch()

                if wrapper.poll() is None:
                    wrapper.terminate()

                    try:
                        wrapper.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        wrapper.kill()
                        wrapper.wait(timeout=5)

                if (observed is not None) and (not anchor_retired):
                    with suppress(ProcessLookupError):
                        os.killpg(observed['anchor'], signal.SIGKILL)

    def assert_recovery_lease_blocked(self) -> None:
        """A live native owner prevents recovery's actual entrypoint dispatch."""
        existing_runs = set((self.checkout / 'tmp').iterdir())

        rejected = subprocess.run(
            [
                'bash',
                str(ROOT / 'host/tools/run_recovery.sh'),
                str(self.checkout),
                self.endpoint,
                self.original.name,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(75, rejected.returncode, rejected.stderr)
        self.assertIn('exclusive checkout lease', rejected.stderr)
        self.assertIn(str(self.checkout), rejected.stderr)
        self.assertIn('ownership is unproven', rejected.stderr)
        self.assertIn('retire before retrying', rejected.stderr)
        self.assertEqual(existing_runs, set((self.checkout / 'tmp').iterdir()))
        self.assertTrue(self.original.is_dir())
        self.assertFalse((self.original / 'images.json').exists())


def native_lease_client() -> None:
    """Drop the child's checkout FDs so the witness depends on its real anchor."""
    (checkout, ready, release, finished) = map(Path, sys.argv[1:])
    lease_fds = []

    for descriptor in Path('/proc/self/fd').iterdir():
        try:
            if descriptor.readlink() == checkout:
                lease_fds.append(int(descriptor.name))
        except FileNotFoundError:
            continue  # The descriptor enumerator may have closed its own FD.

    for descriptor in lease_fds:
        os.close(descriptor)

    pending = ready.with_suffix('.pending')

    pending.write_text(json.dumps({'pid': os.getpid(), 'anchor': os.getppid(), 'closed_checkout_fds': len(lease_fds)}))
    pending.replace(ready)
    deadline = time.monotonic() + 30

    while not release.exists():
        if not (time.monotonic() < deadline):
            raise TimeoutError('Native lease fixture was not released')

        time.sleep(0.01)

    finished.touch()


if __name__ == '__main__':
    if sys.argv[1] == '--unrelated-client':
        # A real comm name triggers the former global veto without an executable
        # on the checker's intentionally noexec fixture mount.
        if ctypes.CDLL(None, use_errno=True).prctl(15, b'docker', 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot name the unrelated client fixture')

        Path(sys.argv[2]).touch()
        time.sleep(30)
    else:
        native_lease_client()
