"""Provider admission and retirement join the original native workspace owner.

Native file deletion, stalled writes and process death are exercised by the
installed runner tests; these cases control acknowledgements at that boundary.
"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from provider_core.upload_file import UploadFailed
from provider_core.upload_workspace import UploadWorkspace, UploadWorkspaceExpired, UploadWorkspaceExpiryFailed
from tests.fakes.acquisition import file_sources


class SourceAcknowledgements:
    def __init__(self, *, lifetime):
        self.expires_at = asyncio.get_running_loop().time() + lifetime
        self.directory = None
        self.entered = asyncio.Event()
        self.release_open = asyncio.Event()
        self.closed = False
        self.open_interrupted = False
        self.close_calls = 0

    async def open(self):
        self.entered.set()

        try:
            await self.release_open.wait()
        except asyncio.CancelledError:
            self.open_interrupted = True

            raise

        self.directory = '/native/acknowledged-source'

    async def close(self):
        self.close_calls += 1

        if not ((not self.open_interrupted) and (self.directory is not None)):
            raise UploadFailed(f"Original native opening remains unresolved; {self.open_interrupted=}, {self.directory is not None=}")

        self.closed = True


class UploadWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def workspace(self, source, *, reserve, uploads=None, readers=None):
        if uploads is None:
            uploads = SimpleNamespace(retire=AsyncMock())

        if readers is None:
            readers = AsyncMock()

        return UploadWorkspace(source, uploads=uploads, retirement_seconds=reserve, retire_readers=readers)

    async def test_explicit_retirement_waits_for_the_original_open_acknowledgement(self):
        source = SourceAcknowledgements(lifetime=10)
        workspace = self.workspace(source, reserve=0.03)
        opening = asyncio.create_task(workspace.open())

        await source.entered.wait()
        retirement = asyncio.create_task(workspace.retire())

        await asyncio.sleep(0)
        self.assertEqual(source.close_calls, 0)
        self.assertFalse(retirement.done())
        source.release_open.set()

        with self.assertRaises(UploadFailed):
            await opening

        await retirement
        self.assertTrue(source.closed)
        self.assertEqual(source.close_calls, 1)

    async def test_expiry_during_unacknowledged_open_never_reports_successful_removal(self):
        source = SourceAcknowledgements(lifetime=0.12)
        workspace = self.workspace(source, reserve=0.07)
        opening = asyncio.create_task(workspace.open())

        await source.entered.wait()

        with self.assertRaises(asyncio.CancelledError):
            await opening

        with self.assertRaises(UploadWorkspaceExpiryFailed):
            await workspace.wait_closed()

        self.assertTrue(source.open_interrupted)
        self.assertFalse(source.closed)

        with self.assertRaises(UploadWorkspaceExpired):
            workspace.require_available()

    async def test_reader_and_upload_failures_are_both_retained_before_native_close(self):
        source = SourceAcknowledgements(lifetime=10)

        source.release_open.set()
        reader_failure = OSError('reader cleanup')
        transfer_failure = OSError('transport cleanup')
        readers = AsyncMock(side_effect=reader_failure)
        uploads = SimpleNamespace(retire=AsyncMock(side_effect=transfer_failure))
        workspace = self.workspace(source, reserve=0.03, uploads=uploads, readers=readers)

        await workspace.open()

        with self.assertRaises(BaseExceptionGroup) as caught:
            await workspace.retire()

        self.assertEqual(caught.exception.exceptions, (reader_failure, transfer_failure))
        self.assertEqual(source.close_calls, 0)
        readers.side_effect = None
        uploads.retire.side_effect = None

        await workspace.retire()
        self.assertTrue(source.closed)

    async def test_native_close_failure_remains_owned_and_can_be_observed_again(self):
        source = SourceAcknowledgements(lifetime=10)

        source.release_open.set()
        original_close = source.close
        failure = OSError('native removal acknowledgement unavailable')
        source.close = AsyncMock(side_effect=failure)
        workspace = self.workspace(source, reserve=0.03)

        await workspace.open()

        with self.assertRaises(OSError) as caught:
            await workspace.retire()

        self.assertIs(caught.exception, failure)
        self.assertFalse(source.closed)
        source.close = original_close

        await workspace.retire()
        self.assertTrue(source.closed)

    async def test_cancelling_retirement_observation_keeps_original_reader_join(self):
        source = SourceAcknowledgements(lifetime=10)

        source.release_open.set()
        (entered, release) = (asyncio.Event(), asyncio.Event())

        async def readers(*, deadline):
            entered.set()
            await release.wait()

        workspace = self.workspace(source, readers=readers, reserve=1)

        await workspace.open()
        waiter = asyncio.create_task(workspace.retire())

        await entered.wait()
        waiter.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await waiter

        self.assertFalse(source.closed)
        release.set()
        await workspace.retire()
        self.assertEqual(source.close_calls, 1)
        self.assertTrue(source.closed)

    async def test_idle_expiry_seals_admission_and_keeps_granted_directory_as_provenance(self):
        source = SourceAcknowledgements(lifetime=0.15)

        source.release_open.set()
        workspace = self.workspace(source, reserve=0.08)

        await workspace.open()
        original_directory = workspace.directory
        original_deadline = workspace.expires_at

        workspace.require_available()
        await workspace.wait_closed()
        self.assertTrue(source.closed)
        self.assertEqual(workspace.directory, original_directory)
        self.assertEqual(workspace.expires_at, original_deadline)

        with self.assertRaises(UploadWorkspaceExpired):
            workspace.require_available()

    async def test_late_removal_is_not_reported_as_meeting_the_fixed_deadline(self):
        source = SourceAcknowledgements(lifetime=0.12)

        source.release_open.set()
        original_close = source.close
        release = asyncio.Event()

        async def delayed_close():
            await release.wait()
            await original_close()

        source.close = delayed_close
        workspace = self.workspace(source, reserve=0.06)

        await workspace.open()

        with self.assertRaises(UploadWorkspaceExpiryFailed):
            await workspace.wait_closed()

        self.assertFalse(source.closed)
        release.set()

        with self.assertRaises(UploadWorkspaceExpiryFailed):
            await workspace.retire()

        self.assertTrue(source.closed)

    async def test_insufficient_work_interval_refuses_before_native_open(self):
        source = SourceAcknowledgements(lifetime=0.05)
        workspace = self.workspace(source, reserve=0.1)

        with self.assertRaises(UploadWorkspaceExpired):
            await workspace.open()

        self.assertFalse(source.entered.is_set())
        self.assertIsNone(source.directory)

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

            self.assertEqual(api.calls, [])
        finally:
            finish.set()
            await retirement
