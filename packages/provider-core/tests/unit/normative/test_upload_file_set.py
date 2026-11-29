"""Observed-member cache validity and verified reader facts share SDK owners."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import signal
import stat
import time
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.api_errors import ApiFailure
from provider_core.payload import JsonDataclassCodec
from provider_core.process_host import ProcessSourceFileWriter
from provider_core.upload_file import UploadFailed, UploadFileReadFailed, UploadFileSet, UploadInputRejected
from provider_core.upload_workspace import UploadWorkspace, UploadWorkspaceExpired
from tests.fakes.analysis_calls import AnalysisCallsTestCase
from provider_core.validation.upstream.nmr.v1.upload_response import UploadSet
from tests.fakes.acquisition import file_sources, store_headers
from tests.fakes.transport import Client, Stream
from tests.fakes.uploads import UPLOAD_REF


class FileSetCacheTests(AnalysisCallsTestCase):
    source_cache = True

    async def asyncSetUp(self):
        await super().asyncSetUp()

        (self.uploads, self.api, self.store, self.client) = file_sources()
        self.api.retire = AsyncMock()

        self.calls = self.open_calls()
        self.workspace = UploadWorkspace(
            self.calls.source_workspace(expires_at=time.monotonic() + 60),
            uploads=self.uploads, retirement_seconds=10, retire_readers=self.calls.close,
        )

        await self.workspace.open()
        self.directory = Path(self.workspace.directory)
        await self.workspace.inspect()

    async def asyncTearDown(self):
        await self.workspace.retire()

    async def acquire(self):
        client = Client(Stream([b'geometry']), headers=store_headers(b'geometry'))

        with patch('provider_core.adapters.httpcore.httpcore.AsyncConnectionPool', return_value=client):
            return await self.workspace.acquire(UPLOAD_REF)

    async def test_unchanged_member_reuses_original_transfer_without_spending_work_again(self):
        original = await self.acquire()
        requests, received = self.uploads.requests_started, self.uploads.received_bytes

        self.assertIs(await self.workspace.acquire(UPLOAD_REF), original)
        self.assertEqual((requests, received), (self.uploads.requests_started, self.uploads.received_bytes))
        self.assertEqual(self.workspace.selection().read()[UPLOAD_REF].data, b'geometry')

    async def test_completed_transfer_retains_receipt_when_expiry_refuses_its_delivery(self):
        completed = []
        acquire = self.uploads._acquire_to
        require_lifetime = self.workspace._require_lifetime

        async def record_completion(*args, **kwargs):
            receipt = await acquire(*args, **kwargs)

            completed.append(receipt)

            return receipt

        def expire_after_verified_handoff():
            if completed:
                self.workspace._begin_expiry()

            require_lifetime()

        with patch.object(self.uploads, '_acquire_to', side_effect=record_completion), \
             patch.object(self.workspace, '_require_lifetime', side_effect=expire_after_verified_handoff):
            with self.assertRaises(UploadWorkspaceExpired):
                await self.acquire()

        self.assertEqual(len(completed), 1)
        self.assertIs(self.workspace.receipts[UPLOAD_REF], completed[0])
        self.assertEqual(self.uploads.received_bytes, 8)
        await self.workspace.wait_closed()
        self.assertFalse(self.directory.exists())

        with self.assertRaises(UploadWorkspaceExpired):
            self.workspace.selection()

    async def test_native_finish_retains_receipt_before_transfer_budget_refuses_delivery(self):
        finish = ProcessSourceFileWriter.finish

        async def expire_at_finish(writer, *, on_finished):
            def receive(receipt):
                on_finished(receipt)
                self.uploads._deadline = time.monotonic() - 1

            return await finish(writer, on_finished=receive)

        with patch.object(ProcessSourceFileWriter, 'finish', expire_at_finish):
            with self.assertRaises(UploadFailed):
                await self.acquire()

        receipt = self.workspace.receipts[UPLOAD_REF]
        self.assertEqual(receipt.byte_length, 8)
        self.assertEqual(self.uploads.received_bytes, 8)
        self.assertEqual((self.directory / receipt.name).read_bytes(), b'geometry')
        self.assertFalse(self.uploads._transfer_owner.file_cleanup_pending)
        await self.workspace.retire()
        self.assertFalse(self.directory.exists())

    async def test_cancelled_finish_retains_late_native_receipt_without_aborting_it(self):
        finish = ProcessSourceFileWriter.finish
        entered = asyncio.Event()

        async def stop_before_finish(writer, *, on_finished):
            os.kill(self.host.process_id, signal.SIGSTOP)
            entered.set()
            return await finish(writer, on_finished=on_finished)

        with patch.object(ProcessSourceFileWriter, 'finish', stop_before_finish):
            acquiring = asyncio.create_task(self.acquire())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                self.assertTrue(self.workspace._source.pending)
                acquiring.cancel()
                await asyncio.sleep(0)
            finally:
                os.kill(self.host.process_id, signal.SIGCONT)
            with self.assertRaises(asyncio.CancelledError):
                await acquiring

        receipt = self.workspace.receipts[UPLOAD_REF]
        self.assertEqual(receipt.byte_length, 8)
        self.assertEqual(self.uploads.received_bytes, 8)
        self.assertEqual((self.directory / receipt.name).read_bytes(), b'geometry')
        self.assertFalse(self.uploads._transfer_owner.file_cleanup_pending)
        await self.workspace.retire()
        self.assertFalse(self.directory.exists())

    async def test_metadata_change_invalidates_exact_selection_and_requires_new_transfer(self):
        original = await self.acquire()
        selected = self.workspace.selection()
        self.api.member = replace(self.api.member, description='changed scientific description')

        await self.workspace.inspect()
        self.assertEqual(self.workspace.selection().receipts, ())

        with self.assertRaises(UploadInputRejected):
            self.workspace.require_available(selection=selected)

        replacement = await self.acquire()

        self.assertNotEqual(original.name, replacement.name)
        self.assertEqual(self.uploads.received_bytes, 16)
        self.assertEqual(selected.read()[UPLOAD_REF].data, b'geometry')  # provenance is not admission
        self.workspace.require_available(selection=self.workspace.selection())

    async def test_removed_then_identical_reappearing_member_cannot_revive_old_receipt(self):
        original = await self.acquire()
        member = self.api.member
        self.api.member = None

        await self.workspace.inspect()
        self.api.member = member

        await self.workspace.inspect()

        with self.assertRaises(UploadInputRejected):
            self.workspace.selection((UPLOAD_REF,))

        self.assertIs(self.workspace.receipts[UPLOAD_REF], original)
        replacement = await self.acquire()

        self.assertNotEqual(original.name, replacement.name)
        self.assertEqual(self.uploads.received_bytes, 16)

    async def test_failed_replacement_never_presents_historical_receipt_as_current(self):
        original = await self.acquire()
        self.api.member = replace(self.api.member, description='changed')

        await self.workspace.inspect()
        failure = ApiFailure('issue Upload read grant', reason='fixture unavailable')
        self.api.grant = failure

        with self.assertRaises(UploadFailed) as caught:
            await self.workspace.acquire(UPLOAD_REF)

        self.assertIs(caught.exception.cause, failure)
        self.assertIs(self.workspace.receipts[UPLOAD_REF], original)

        with self.assertRaises(UploadInputRejected):
            self.workspace.selection((UPLOAD_REF,))

    async def test_grant_refresh_observation_invalidates_changed_sibling_without_extra_inspection(self):
        first = self.api.member
        other_ref = 'upload:sha256:' + 'b' * 64
        second = replace(first, upload_ref=other_ref)
        members = (first, second)

        async def observe(job_ref):
            return UploadSet(job_ref, members)

        self.api.uploads = observe

        await self.workspace.inspect()
        original = await self.acquire()
        members = (replace(first, description='changed sibling'), second)

        with self.assertRaises(UploadInputRejected):
            await self.workspace.acquire(other_ref)

        self.assertEqual(self.workspace.membership.members, members)
        self.assertIs(self.workspace.receipts[UPLOAD_REF], original)

        with self.assertRaises(UploadInputRejected):
            self.workspace.selection((UPLOAD_REF,))

    async def test_expiry_denies_cached_acquisition_and_selection_but_retains_provenance(self):
        original = await self.acquire()
        selected = self.workspace.selection()

        with patch('provider_core.upload_workspace.monotonic', return_value=self.workspace.expires_at - 0.1):
            with self.assertRaises(UploadWorkspaceExpired):
                await self.workspace.acquire(UPLOAD_REF)

            with self.assertRaises(UploadWorkspaceExpired):
                self.workspace.selection()

            with self.assertRaises(UploadWorkspaceExpired):
                self.workspace.require_available(selection=selected)

        await self.workspace.wait_closed()
        self.assertFalse(self.directory.exists())
        self.assertIs(self.workspace.receipts[UPLOAD_REF], original)

    async def test_foreign_workspace_descriptor_is_operational_and_never_admitted(self):
        await self.acquire()
        selected = self.workspace.selection()
        await self.workspace.retire()

        next_calls = self.open_calls()
        (uploads, api, _store, _client) = file_sources()
        api.retire = AsyncMock()
        other = UploadWorkspace(
            next_calls.source_workspace(expires_at=time.monotonic() + 60),
            uploads=uploads, retirement_seconds=10, retire_readers=next_calls.close,
        )
        await other.open()
        await other.inspect()

        try:
            with self.assertRaises(UploadFailed) as caught:
                other.require_available(selection=selected)

            self.assertNotIsInstance(caught.exception, UploadInputRejected)
        finally:
            await other.retire()

    async def test_detached_codec_roundtrip_keeps_reader_hash_and_total_byte_checks(self):
        receipt = await self.acquire()
        files = self.workspace.selection((UPLOAD_REF, UPLOAD_REF))

        self.assertEqual(files.receipts, (receipt,))
        codec = JsonDataclassCodec.for_type(UploadFileSet)
        restored = codec.decode(codec.encode(files))

        self.assertEqual(restored.read()[UPLOAD_REF].data, b'geometry')

        with self.assertRaises(UploadFileReadFailed):
            replace(restored, maximum_total_bytes=7).read()

        (self.directory / receipt.name).write_bytes(b'changed!')

        with self.assertRaises(UploadFileReadFailed):
            restored.read()

    async def test_read_refuses_a_symlink_directory_without_following_it(self):
        await self.acquire()
        link = self.root / 'symlink'

        link.symlink_to(self.directory, target_is_directory=True)

        with self.assertRaises(UploadFileReadFailed):
            replace(self.workspace.selection(), directory=str(link)).read()

    async def test_uncertain_directory_close_preserves_primary_and_reader_retirement_evidence(self):
        await self.acquire()
        files = replace(self.workspace.selection(), maximum_total_bytes=7)
        original_close = os.close
        held = []
        failure = OSError('fixture close did not retire the directory descriptor')

        def close(descriptor):
            if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                original_close(descriptor)
                return

            held.append(descriptor)
            raise failure

        try:
            with patch('provider_core.upload_file.os.close', side_effect=close):
                with self.assertRaises(UploadFileReadFailed) as caught:
                    files.read()

            self.assertEqual(1, len(held))
            self.assertEqual(1, len(caught.exception.cleanup_failures))
            self.assertIs(caught.exception.cleanup_failures[0].cause, failure)
            os.fstat(held[0])  # Real descriptor remains live; no false close proof.
        finally:
            for descriptor in held:
                original_close(descriptor)
