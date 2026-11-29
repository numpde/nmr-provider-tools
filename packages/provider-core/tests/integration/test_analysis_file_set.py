"""Real acquisitions remain scoped when queued through the scientific host."""

import asyncio
import time
from unittest.mock import AsyncMock, patch

from provider_core.upload_file import UploadInputRejected
from provider_core.upload_workspace import UploadWorkspace
from tests.fakes.acquisition import file_sources
from tests.fakes.analysis_calls import AnalysisCallsTestCase, AnalysisCallScience, Input
from tests.fakes.uploads import UPLOAD_REF


class AnalysisFileSetTests(AnalysisCallsTestCase):
    async def acquire_workspace(self, calls):
        uploads, api, _store, client = file_sources()
        api.retire = AsyncMock()
        workspace = UploadWorkspace(
            self.root / "verified-sources",
            uploads=uploads,
            expires_at=time.monotonic() + 60,
            retirement_seconds=10,
            file_retirement_seconds=1,
            retire_readers=calls.close,
        )
        workspace.open()
        self.addAsyncCleanup(workspace.retire)
        await workspace.inspect()

        with patch("provider_core.adapters.httpcore.httpcore.AsyncConnectionPool", return_value=client):
            receipt = await workspace.acquire(UPLOAD_REF)

        return workspace, api, receipt

    async def test_file_set_crosses_worker_codec_and_reads_verified_bytes(self):
        calls = self.open_calls()
        workspace, _api, receipt = await self.acquire_workspace(calls)
        files = workspace.selection((UPLOAD_REF,))

        result = await calls.invoke(
            method=AnalysisCallScience.read_sources,
            scientific_input=files,
            require_execution=lambda: workspace.require_available(selection=files),
        )

        self.assertEqual("geometry", result.data)
        self.assertEqual(receipt.content_hash, result.content_hash)
        self.assertTrue((self.root / "source-read-started").exists())
        await workspace.retire()
        self.assertFalse(workspace.directory.exists())
        self.assertFalse(self.host.retiring)

    async def test_queued_file_selection_is_rechecked_before_worker_effect(self):
        calls = self.open_calls()
        workspace, api, _receipt = await self.acquire_workspace(calls)
        files = workspace.selection((UPLOAD_REF,))
        first = asyncio.create_task(
            calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=3)),
        )
        self.addCleanup((self.root / "release-calculation").touch)

        async with asyncio.timeout(5):
            while not (self.root / "calculation_started").exists():
                if first.done():
                    await first
                await asyncio.sleep(0.01)

        queued = asyncio.create_task(calls.invoke(
            method=AnalysisCallScience.read_sources,
            scientific_input=files,
            require_execution=lambda: workspace.require_available(selection=files),
        ))
        await asyncio.sleep(0)
        self.assertFalse(queued.done())
        api.member = None
        await workspace.inspect()
        (self.root / "release-calculation").touch()
        await first

        with self.assertRaises(UploadInputRejected):
            await queued

        self.assertFalse((self.root / "source-read-started").exists())
        await workspace.retire()
        self.assertFalse(workspace.directory.exists())
