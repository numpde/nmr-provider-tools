"""Private sources outlive transfers and readers, including failed retirement."""

import asyncio
import os
import threading
import sys
import json
import time
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.upload_file import UploadFailed, read_upload_files
from provider_core.validation.upstream.nmr.v1.upload_response import UploadMember, UploadSet
from provider_core.upload_workspace import UploadWorkspace, UploadWorkspaceExpired, UploadWorkspaceExpiryFailed
from tests.fakes.acquisition import file_sources
from tests.fakes.uploads import UPLOAD_REF


class UploadWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_transfer_settles_original_file_before_directory_removal(self):
        uploads, api, _, _ = file_sources()
        api.retire = AsyncMock()
        await uploads.inspect()
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        chmod = os.fchmod

        def held_chmod(descriptor, mode):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(timeout=3):
                raise TimeoutError("fixture file creation did not resume")
            chmod(descriptor, mode)

        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=uploads, retirement_seconds=0.02, file_retirement_seconds=0.02,
                                        retire_readers=AsyncMock())
            workspace.open()
            with patch("provider_core.uploads.os.fchmod", side_effect=held_chmod):
                acquisition = asyncio.create_task(workspace.acquire(UPLOAD_REF))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    acquisition.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await acquisition
                    self.assertTrue(directory.exists())
                    self.assertTrue(list(directory.iterdir()))
                finally:
                    release.set()
                    if not acquisition.done():
                        acquisition.cancel()
                    await asyncio.gather(acquisition, return_exceptions=True)
                    await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_direct_acquisition_cannot_start_during_transport_retirement(self):
        uploads, api, _, _ = file_sources()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def retire_api():
            entered.set()
            await finish.wait()

        api.retire = retire_api
        retirement = asyncio.create_task(uploads.retire())
        await entered.wait()
        try:
            with self.assertRaises(UploadFailed):
                await uploads.inspect()
            with self.assertRaises(UploadFailed):
                await uploads.acquire(UPLOAD_REF)
            self.assertEqual(api.calls, [])
        finally:
            finish.set()
            await retirement

    async def test_retirement_waits_for_acquisition_and_refuses_new_work(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            entered, finish = asyncio.Event(), asyncio.Event()

            async def acquire(upload_ref, **kwargs):
                entered.set()
                await finish.wait()
                return SimpleNamespace(upload_ref=upload_ref)

            uploads = SimpleNamespace(
                acquire_file=acquire,
                retire=AsyncMock(),
                observed_membership=UploadSet(
                    "job:example",
                    (UploadMember(UPLOAD_REF, "fixture", 0, None),),
                ),
            )
            readers = AsyncMock()
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=uploads, retirement_seconds=1, file_retirement_seconds=1,
                                        retire_readers=readers)
            workspace.open()
            acquisition = asyncio.create_task(workspace.acquire(UPLOAD_REF))
            await entered.wait()
            retirement = asyncio.create_task(workspace.retire())
            await asyncio.sleep(0)
            readers.assert_not_awaited()
            self.assertTrue(directory.exists())
            finish.set()
            await acquisition
            await retirement
            readers.assert_awaited_once()
            self.assertFalse(directory.exists())
            with self.assertRaises(UploadFailed):
                await workspace.acquire(UPLOAD_REF)

    async def test_transport_retirement_failure_retains_workspace(self):
        uploads, api, store, _ = file_sources()
        api.retire = AsyncMock()
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=uploads, retirement_seconds=1, file_retirement_seconds=1,
                                        retire_readers=AsyncMock())
            workspace.open()
            with patch.object(store, "retire", new=AsyncMock(side_effect=RuntimeError("I/O remains active"))):
                with self.assertRaises(BaseExceptionGroup):
                    await workspace.retire()
                self.assertTrue(directory.exists())
            await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_real_acquisition_stays_readable_until_readers_retire(self):
        uploads, api, store, client = file_sources()
        api.retire = AsyncMock()
        await uploads.inspect()
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")

            async def retire_readers(*, deadline):
                descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    snapshots = read_upload_files(
                        receipts, job_ref=uploads.job_ref,
                        directory_fd=descriptor, maximum_bytes=100, maximum_total_bytes=100,
                    )
                    self.assertEqual(snapshots[UPLOAD_REF].data, b"geometry")
                finally:
                    os.close(descriptor)

            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=uploads, retirement_seconds=1, file_retirement_seconds=1,
                                        retire_readers=retire_readers)
            workspace.open()
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
                receipt = await workspace.acquire(UPLOAD_REF)
            self.assertEqual(uploads.received_bytes, 8)
            self.assertIs(workspace.receipts[UPLOAD_REF], receipt)
            receipts = dict(workspace.receipts)
            await workspace.retire()
            self.assertFalse(directory.exists())
            self.assertTrue(store.retirement_confirmed)
            api.retire.assert_awaited_once()
            await workspace.retire()
            with self.assertRaises(UploadFailed):
                await workspace.acquire(UPLOAD_REF)

    async def test_failed_reader_retirement_retains_sources_and_can_retry(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            readers = AsyncMock(side_effect=[RuntimeError("reader still running"), None])
            uploads = SimpleNamespace(retire=AsyncMock())
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=uploads, retirement_seconds=1, file_retirement_seconds=1,
                                        retire_readers=readers)
            workspace.open()
            Path(directory, "retained").write_bytes(b"input")
            with self.assertRaises(BaseExceptionGroup):
                await workspace.retire()
            self.assertEqual(Path(directory, "retained").read_bytes(), b"input")
            uploads.retire.assert_awaited_once()
            await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_cancelled_reader_join_retains_workspace(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            readers = AsyncMock(side_effect=asyncio.CancelledError())
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=SimpleNamespace(retire=AsyncMock()),
                                        retirement_seconds=1, file_retirement_seconds=1, retire_readers=readers)
            workspace.open()
            with self.assertRaises(asyncio.CancelledError):
                await workspace.retire()
            self.assertTrue(directory.exists())
            readers.side_effect = None
            await workspace.retire()

    async def test_existing_workspace_is_never_removed(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            directory.mkdir()
            Path(directory, "retained").write_bytes(b"input")
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=SimpleNamespace(retire=AsyncMock()),
                                        retirement_seconds=1, file_retirement_seconds=1, retire_readers=AsyncMock())
            with self.assertRaises(FileExistsError):
                workspace.open()
            await workspace.retire()
            self.assertEqual(Path(directory, "retained").read_bytes(), b"input")

    async def test_uncertain_close_is_not_retried_or_deleted(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, expires_at=asyncio.get_running_loop().time() + 10, uploads=SimpleNamespace(retire=AsyncMock()),
                                        retirement_seconds=1, file_retirement_seconds=1, retire_readers=AsyncMock())
            workspace.open()
            close = os.close

            def uncertain_close(descriptor):
                close(descriptor)
                raise OSError("closure not confirmed")

            with patch("provider_core.upload_workspace.os.close", side_effect=uncertain_close) as closed:
                with self.assertRaises(UploadFailed):
                    await workspace.retire()
                with self.assertRaises(BaseExceptionGroup):
                    await workspace.retire()
                self.assertEqual(closed.call_count, 1)
            self.assertTrue(directory.exists())

    async def test_idle_cache_expires_without_another_caller_and_access_does_not_extend_it(self):
        uploads, api, store, client = file_sources()
        api.retire = AsyncMock()
        await uploads.inspect()
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            deadline = asyncio.get_running_loop().time() + 1
            workspace = UploadWorkspace(directory, uploads=uploads, expires_at=deadline,
                                        retirement_seconds=0.75, file_retirement_seconds=0.75, retire_readers=AsyncMock())
            workspace.open()
            with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
                receipt = await workspace.acquire(UPLOAD_REF)
            self.assertTrue((directory / receipt.name).is_file())
            workspace.require_available()
            facts = workspace.receipts
            await asyncio.wait_for(workspace.wait_closed(), 2)
            self.assertFalse(directory.exists())
            self.assertLess(asyncio.get_running_loop().time(), deadline)
            self.assertIs(facts[UPLOAD_REF], receipt)
            with self.assertRaises(UploadWorkspaceExpired):
                workspace.require_available()
            with self.assertRaises(UploadWorkspaceExpired):
                await workspace.acquire(UPLOAD_REF)
            await workspace.retire()

    async def test_expiry_cancels_and_joins_active_transfer_before_deletion(self):
        entered, ended = asyncio.Event(), asyncio.Event()
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")

            async def acquire(upload_ref, *, directory_fd, **kwargs):
                descriptor = os.open("partial", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=directory_fd)
                try:
                    os.write(descriptor, b"source")
                    entered.set()
                    await asyncio.Event().wait()
                finally:
                    os.close(descriptor)
                    ended.set()

            async def retire_uploads():
                self.assertTrue(ended.is_set())
                self.assertTrue(directory.exists())

            uploads = SimpleNamespace(
                acquire_file=acquire,
                retire=retire_uploads,
                observed_membership=UploadSet(
                    "job:example",
                    (UploadMember(UPLOAD_REF, "fixture", 0, None),),
                ),
            )
            workspace = UploadWorkspace(directory, uploads=uploads,
                expires_at=asyncio.get_running_loop().time() + 1,
                retirement_seconds=0.75, file_retirement_seconds=0.75, retire_readers=AsyncMock())
            workspace.open()
            acquisition = asyncio.create_task(workspace.acquire(UPLOAD_REF))
            await entered.wait()
            with self.assertRaises(UploadWorkspaceExpired):
                await asyncio.wait_for(acquisition, 2)
            await workspace.wait_closed()
            self.assertFalse(directory.exists())

    async def test_expiry_stops_and_reaps_a_real_reader_before_removing_its_file(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            worker = None
            deadline = asyncio.get_running_loop().time() + 2

            async def retire_readers(*, deadline):
                self.assertTrue(directory.exists())
                worker.kill()
                await worker.wait()
                self.assertIsNotNone(worker.returncode)
                self.assertLess(asyncio.get_running_loop().time(), deadline)

            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=deadline, retirement_seconds=1, file_retirement_seconds=1, retire_readers=retire_readers)
            workspace.open()
            source = directory / "source"
            source.write_bytes(b"private source")
            worker = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-c",
                "import sys,time; source=open(sys.argv[1],'rb'); print('opened',flush=True); time.sleep(300)",
                str(source), stdout=asyncio.subprocess.PIPE,
            )
            try:
                self.assertEqual(b"opened\n", await asyncio.wait_for(worker.stdout.readline(), 1))
                await asyncio.wait_for(workspace.wait_closed(), 3)
                self.assertFalse(directory.exists())
                self.assertIsNotNone(worker.returncode)
            finally:
                if worker.returncode is None:
                    worker.kill()
                    await worker.wait()
                await workspace.retire()

    async def test_unconfirmed_reader_shutdown_fails_the_fixed_deadline_without_false_deletion(self):
        entered, finish = asyncio.Event(), asyncio.Event()
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")

            async def retire_readers(*, deadline):
                entered.set()
                await finish.wait()

            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 0.3,
                retirement_seconds=0.2, file_retirement_seconds=0.2, retire_readers=retire_readers)
            workspace.open()
            (directory / "source").write_bytes(b"private source")
            await entered.wait()
            try:
                with self.assertRaises(UploadWorkspaceExpiryFailed) as failure:
                    await asyncio.wait_for(workspace.wait_closed(), 1)
                self.assertIsInstance(failure.exception.cause, TimeoutError)
                self.assertTrue(directory.exists())
                with self.assertRaises(UploadWorkspaceExpired):
                    workspace.require_available()
            finally:
                finish.set()
                with self.assertRaises(UploadWorkspaceExpiryFailed):
                    await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_reader_shutdown_failure_retains_original_cause_and_is_retryable(self):
        original = RuntimeError("reader shutdown failed")
        readers = AsyncMock(side_effect=[original, None])
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 1,
                retirement_seconds=0.8, file_retirement_seconds=0.8, retire_readers=readers)
            workspace.open()
            with self.assertRaises(UploadWorkspaceExpiryFailed) as failure:
                await asyncio.wait_for(workspace.wait_closed(), 2)
            self.assertIs(original, failure.exception.cause.exceptions[0])
            from provider_core.diagnostic_reporting import admit_diagnostic
            from provider_core.diagnostics import failure_evidence
            captured, _ = admit_diagnostic(failure.exception)
            operator = json.dumps(failure_evidence(captured, secrets=()))
            self.assertIn("RuntimeError", operator)
            self.assertIn(failure.exception.reason, operator)
            self.assertTrue(directory.exists())
            with self.assertRaises(UploadWorkspaceExpiryFailed):
                await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_cancelling_expiry_observation_does_not_abandon_the_owned_shutdown(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 1,
                retirement_seconds=0.8, file_retirement_seconds=0.8, retire_readers=AsyncMock())
            workspace.open()
            observer = asyncio.create_task(workspace.wait_closed())
            await asyncio.sleep(0)
            observer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await observer
            await asyncio.wait_for(workspace.wait_closed(), 2)
            self.assertFalse(directory.exists())

    async def test_retry_joins_original_cleanup_before_rethrowing_the_failed_expiry(self):
        entered, finish = asyncio.Event(), asyncio.Event()
        attempt = 0

        async def retire_readers(*, deadline):
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                raise RuntimeError("first shutdown was unconfirmed")
            entered.set()
            await finish.wait()

        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 1,
                retirement_seconds=0.8, file_retirement_seconds=0.8, retire_readers=retire_readers)
            workspace.open()
            with self.assertRaises(UploadWorkspaceExpiryFailed):
                await workspace.wait_closed()
            retry = asyncio.create_task(workspace.retire())
            try:
                await entered.wait()
                self.assertFalse(retry.done())
                self.assertTrue(directory.exists())
            finally:
                finish.set()
                with self.assertRaises(UploadWorkspaceExpiryFailed):
                    await retry
            self.assertFalse(directory.exists())

    async def test_delayed_event_loop_does_not_claim_late_removal_met_the_deadline(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")

            async def retire_readers(*, deadline):
                # Synchronous work prevents timer dispatch: completion itself
                # must still check the actual clock before claiming compliance.
                time.sleep(max(0, deadline - time.monotonic()) + 0.02)

            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 0.15,
                retirement_seconds=0.1, file_retirement_seconds=0.1, retire_readers=retire_readers)
            workspace.open()
            with self.assertRaises(UploadWorkspaceExpiryFailed):
                await workspace.wait_closed()
            with self.assertRaises(UploadWorkspaceExpiryFailed):
                await workspace.retire()
            self.assertFalse(directory.exists())

    async def test_deadline_without_a_teardown_reserve_refuses_before_creating_files(self):
        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=asyncio.get_running_loop().time() + 0.1,
                retirement_seconds=0.2, file_retirement_seconds=0.2, retire_readers=AsyncMock())
            with self.assertRaises(UploadWorkspaceExpired):
                workspace.open()
            self.assertFalse(directory.exists())

    async def test_blocked_removal_cannot_block_expiry_or_start_a_second_destructive_operation(self):
        entered = asyncio.Event()
        release, started = threading.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        remove = shutil.rmtree

        def held_removal(directory):
            if started.is_set():
                raise RuntimeError("A second deletion raced the original pending operation")
            started.set()
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(timeout=3):
                raise TimeoutError("Fixture deletion did not resume")
            remove(directory)

        with TemporaryDirectory() as parent:
            directory = Path(parent, "sources")
            workspace = UploadWorkspace(directory, uploads=SimpleNamespace(retire=AsyncMock()),
                expires_at=loop.time() + 0.3,
                retirement_seconds=0.2, file_retirement_seconds=0.2, retire_readers=AsyncMock())
            workspace.open()
            (directory / "source").write_bytes(b"private input")
            retry = None
            with patch("provider_core.upload_workspace.shutil.rmtree", side_effect=held_removal):
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    with self.assertRaises(UploadWorkspaceExpiryFailed):
                        await asyncio.wait_for(workspace.wait_closed(), 0.8)
                    self.assertTrue(directory.exists())
                    retry = asyncio.create_task(workspace.retire())
                    await asyncio.sleep(0.01)
                    self.assertFalse(retry.done())
                finally:
                    release.set()
                    with self.assertRaises(UploadWorkspaceExpiryFailed):
                        await workspace.retire()
                    if retry is not None:
                        with self.assertRaises(UploadWorkspaceExpiryFailed):
                            await retry
            self.assertFalse(directory.exists())
