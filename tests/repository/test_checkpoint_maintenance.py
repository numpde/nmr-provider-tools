"""Checkpoint maintenance processes coordinate on their granted volume inode."""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tools.container_guard import require_container

require_container()

from hub.weights import _with_volume_lease  # ruffer: ignore[ruff-E402] -- After admission.


class CheckpointVolumeLeaseTests(unittest.TestCase):
    """Maintenance workers coordinate on the mounted volume inode, not a lock file."""

    _child = (
        "import pathlib,sys; "
        "pathlib.Path(sys.argv[1]).write_text('ready\\n'); "
        "sys.stdin.buffer.read(1) if sys.argv[2] == 'hold' else None"
    )

    def _worker_argv(self, *, volume_path: Path, checkpoint_action: str, ready_file: Path, hold: bool) -> list[str]:
        worker_declaration = {
            'entrypoint': [sys.executable, '-B'],
            'command': ['-c', self._child, str(ready_file), 'hold' if hold else 'finish'],
        }

        return (
            _with_volume_lease(
                worker_declaration,
                volume_target=str(volume_path),
                checkpoint_action=checkpoint_action,
            )['entrypoint']
            + worker_declaration['command']
        )

    def _start_holder(self, *, volume_path: Path, checkpoint_action: str, ready_file: Path) -> subprocess.Popen[bytes]:
        lease_holder = subprocess.Popen(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
            self._worker_argv(
                volume_path=volume_path,
                checkpoint_action=checkpoint_action,
                ready_file=ready_file,
                hold=True,
            ),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        self.addCleanup(self._stop_holder, lease_holder)
        deadline = time.monotonic() + 5

        while not ready_file.exists():
            if lease_holder.poll() is not None:
                (_stdout, stderr) = lease_holder.communicate(timeout=2)

                self.fail(f'Checkpoint worker exited before acquiring its lease: {stderr.decode(errors="replace")}')

            self.assertLess(time.monotonic(), deadline, 'Checkpoint worker did not acquire its volume lease.')
            time.sleep(0.01)

        return lease_holder

    def _stop_holder(self, lease_holder: subprocess.Popen[bytes]) -> None:
        if lease_holder.poll() is None:
            lease_holder.kill()

        try:
            lease_holder.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            lease_holder.kill()
            lease_holder.communicate(timeout=3)

    def _run_worker(
        self,
        *,
        volume_path: Path,
        checkpoint_action: str,
        ready_file: Path
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
            self._worker_argv(
                volume_path=volume_path,
                checkpoint_action=checkpoint_action,
                ready_file=ready_file,
                hold=False,
            ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
        )

    def test_python_writer_excludes_both_worker_ports_then_shell_writer_retries_after_exit(self) -> None:
        """A sanitizer lease excludes downloader and verifier, then releases with its process."""

        with tempfile.TemporaryDirectory(prefix='checkpoint lease ') as fixture_directory:
            fixture_root = Path(fixture_directory)
            volume_path = fixture_root / 'volume'

            volume_path.mkdir()
            sanitizer_ready = fixture_root / 'sanitizer ready'

            sanitizer = self._start_holder(
                volume_path=volume_path,
                checkpoint_action='sanitize',
                ready_file=sanitizer_ready,
            )

            try:
                download_ready = fixture_root / 'download should not run'

                blocked_download = self._run_worker(
                    volume_path=volume_path,
                    checkpoint_action='download',
                    ready_file=download_ready,
                )

                verify_ready = fixture_root / 'verify should not run'

                blocked_verify = self._run_worker(
                    volume_path=volume_path,
                    checkpoint_action='verify',
                    ready_file=verify_ready,
                )

                self.assertNotEqual(0, blocked_download.returncode, blocked_download.stderr.decode(errors='replace'))
                self.assertEqual(75, blocked_verify.returncode, blocked_verify.stderr.decode(errors='replace'))
                self.assertFalse(download_ready.exists())
                self.assertFalse(verify_ready.exists())
            finally:
                self._stop_holder(sanitizer)

            retry_ready = fixture_root / 'download retry ready'

            retried_worker = self._run_worker(
                volume_path=volume_path,
                checkpoint_action='download',
                ready_file=retry_ready,
            )

            self.assertEqual(0, retried_worker.returncode, retried_worker.stderr.decode(errors='replace'))
            self.assertTrue(retry_ready.is_file())
            self.assertEqual([], list(volume_path.iterdir()))

    def test_shared_verifiers_coexist_and_keep_download_excluded_until_last_reader_exits(self) -> None:
        """Shared verification leases coexist and prevent writing until all readers retire."""

        with tempfile.TemporaryDirectory(prefix='checkpoint lease ') as fixture_directory:
            fixture_root = Path(fixture_directory)
            volume_path = fixture_root / 'volume'

            volume_path.mkdir()
            first_ready = fixture_root / 'first verifier ready'
            second_ready = fixture_root / 'second verifier ready'

            first_verifier = self._start_holder(
                volume_path=volume_path,
                checkpoint_action='verify',
                ready_file=first_ready,
            )

            try:
                second_verifier = self._start_holder(
                    volume_path=volume_path,
                    checkpoint_action='verify',
                    ready_file=second_ready,
                )

                try:
                    self.assertTrue(first_ready.is_file())
                    self.assertTrue(second_ready.is_file())

                    while_first_holds = self._run_worker(
                        volume_path=volume_path,
                        checkpoint_action='download',
                        ready_file=fixture_root / 'download blocked by both',
                    )

                    self.assertNotEqual(0, while_first_holds.returncode)

                    self._stop_holder(first_verifier)

                    while_second_holds = self._run_worker(
                        volume_path=volume_path,
                        checkpoint_action='download',
                        ready_file=fixture_root / 'download blocked by second',
                    )

                    self.assertNotEqual(0, while_second_holds.returncode)
                finally:
                    self._stop_holder(second_verifier)
            finally:
                self._stop_holder(first_verifier)

            retry_ready = fixture_root / 'download retry ready'

            retried_worker = self._run_worker(
                volume_path=volume_path,
                checkpoint_action='download',
                ready_file=retry_ready,
            )

            self.assertEqual(0, retried_worker.returncode, retried_worker.stderr.decode(errors='replace'))
            self.assertTrue(retry_ready.is_file())
            self.assertEqual([], list(volume_path.iterdir()))
