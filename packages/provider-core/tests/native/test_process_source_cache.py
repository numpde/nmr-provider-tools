"""Exercise native source acquisition through the installed process worker."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import signal
import time

from provider_core.upload_file import UploadFileSet, VerifiedUploadFile
from tests.fakes.analysis_calls import AnalysisCallScience, Input, ReadResult, AnalysisCallsTestCase


class ProcessSourceCacheTests(AnalysisCallsTestCase):
    """Exercise the installed worker through the maintained native fixture."""

    source_cache = True

    def source_workspace(self, calls, *, expires_in):
        return calls.source_workspace(expires_at=time.monotonic() + expires_in)

    async def close_calls(self, calls):
        observation = await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

        self.assertTrue(observation.settled)

    async def test_unopened_workspace_close_preserves_the_original_analysis_and_warm_host(self):
        calls = self.open_calls()
        workspace = self.source_workspace(calls, expires_in=20)
        worker_pid = self.host.process_id

        await workspace.close()
        await workspace.close()
        self.assertTrue(workspace.closed)
        self.assertIsNone(workspace.directory)
        self.assertNotIn(workspace, self.host.source_workspaces)

        with self.assertRaises(RuntimeError):
            await workspace.open()

        calculation = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertEqual(3, calculation.value)
        self.assertEqual(worker_pid, calculation.process_id)
        await self.close_calls(calls)

    async def test_actual_worker_upload_file_set_reads_then_retires_the_native_workspace(self):
        calls = self.open_calls()
        workspace = self.source_workspace(calls, expires_in=20)

        self.assertIsNone(workspace.directory)
        await workspace.open()
        self.assertIsNotNone(workspace.directory)

        payload = b"verified native source bytes"
        content_hash = "sha256:" + hashlib.sha256(payload).hexdigest()
        writer = workspace.incoming_file(expected_bytes=len(payload), expected_hash=content_hash)

        await writer.create()
        await writer.validate()

        source_identities = {
            (observed.st_dev, observed.st_ino)
            for observed in (Path(workspace.directory).stat(), (Path(workspace.directory) / writer.name).stat())
        }
        parent_fds = set()

        for descriptor in os.listdir("/proc/self/fd"):
            try:
                observed = os.stat(f"/proc/self/fd/{descriptor}")
            except FileNotFoundError:
                continue

            parent_fds.add((observed.st_dev, observed.st_ino))

        self.assertFalse(source_identities & parent_fds)

        child_fds = set()

        for descriptor in os.listdir(f"/proc/{self.host.process_id}/fd"):
            try:
                observed = os.stat(f"/proc/{self.host.process_id}/fd/{descriptor}")
            except FileNotFoundError:
                continue

            child_fds.add((observed.st_dev, observed.st_ino))

        self.assertTrue(source_identities.issubset(child_fds))

        await writer.write(payload[:11])
        await writer.write(payload[11:])
        receipt = await writer.finish()

        self.assertEqual(len(payload), receipt["byte_length"])
        self.assertEqual(content_hash, receipt["content_hash"])

        files = UploadFileSet(
            job_ref="source-cache-test",
            directory=workspace.directory,
            receipts=(
                VerifiedUploadFile(
                    job_ref="source-cache-test",
                    upload_ref="member-a",
                    byte_length=len(payload),
                    content_hash=content_hash,
                    name=receipt["name"],
                ),
            ),
            maximum_bytes=len(payload),
            maximum_total_bytes=len(payload),
        )

        read_result = await calls.invoke(method=AnalysisCallScience.read_sources, scientific_input=files)

        self.assertEqual(ReadResult(data=payload.decode("ascii"), content_hash=content_hash), read_result)

        source_path = Path(workspace.directory) / receipt["name"]

        self.assertEqual(payload, source_path.read_bytes())
        await self.close_calls(calls)
        await workspace.close()
        self.assertFalse(source_path.exists())
        self.assertFalse(Path(workspace.directory).exists())

        next_calls = self.open_calls()
        calculation_result = await next_calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertEqual(3, calculation_result.value)
        await self.close_calls(next_calls)

    async def test_cancelled_open_and_create_are_joined_before_forgotten_analysis_abort(self):
        calls = self.open_calls()
        workspace = self.source_workspace(calls, expires_in=20)

        os.kill(self.host.process_id, signal.SIGSTOP)
        opened = asyncio.create_task(workspace.open())

        try:
            await asyncio.wait_for(self._wait_pending(workspace), timeout=5)
            opened.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await opened

            self.assertTrue(workspace.pending)
        finally:
            os.kill(self.host.process_id, signal.SIGCONT)

        await workspace.settle()
        self.assertFalse(workspace.pending)
        self.assertIsNotNone(workspace.directory)

        payload = b"partial source"

        writer = workspace.incoming_file(
            expected_bytes=len(payload),
            expected_hash="sha256:" + hashlib.sha256(payload).hexdigest(),
        )

        os.kill(self.host.process_id, signal.SIGSTOP)
        creating = asyncio.create_task(writer.create())

        try:
            await asyncio.wait_for(self._wait_pending(writer), timeout=5)
            creating.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await creating

            self.assertTrue(writer.pending)
        finally:
            os.kill(self.host.process_id, signal.SIGCONT)

        await writer.settle()
        self.assertFalse(writer.pending)
        self.assertIsNotNone(writer.name)
        self.assertTrue((Path(workspace.directory) / writer.name).exists())

        await self.close_calls(calls)
        await writer.abort()
        await workspace.close()
        self.assertFalse(Path(workspace.directory).exists())

    async def test_runner_scratch_receipt_settles_pending_writer_without_remote_abort(self):
        calls = self.open_calls()
        workspace = self.source_workspace(calls, expires_in=8)

        await workspace.open()
        payload = b"unacknowledged chunk"

        writer = workspace.incoming_file(
            expected_bytes=len(payload),
            expected_hash="sha256:" + hashlib.sha256(payload).hexdigest(),
        )

        await writer.create()
        os.kill(self.host.process_id, signal.SIGSTOP)
        writing = asyncio.create_task(writer.write(payload))

        await asyncio.wait_for(self._wait_pending(writer), timeout=5)
        writing.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await writing

        self.assertTrue(writer.pending)

        # The host's original retirement must kill this stopped process.
        await self.close_calls(calls)
        self.assertTrue(self.session.retirement.scratch_released)
        await writer.abort()
        self.assertFalse(writer.pending)
        self.assertIsNotNone(workspace.failure)
        await workspace.close()
        self.assertFalse(Path(workspace.directory).exists())

    async def test_two_settlement_observers_cannot_forget_a_later_native_write(self):
        calls = self.open_calls()
        workspace = self.source_workspace(calls, expires_in=20)

        await workspace.open()
        writer = workspace.incoming_file(expected_bytes=2, expected_hash="sha256:" + hashlib.sha256(b"ab").hexdigest())

        await writer.create()
        os.kill(self.host.process_id, signal.SIGSTOP)
        writing = asyncio.create_task(writer.write(b"a"))

        await self._wait_pending(writer)
        writing.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await writing

        second_started = asyncio.Event()

        async def first_observer():
            await writer.settle()
            os.kill(self.host.process_id, signal.SIGSTOP)
            second_started.set()
            await writer.write(b"b")

        first = asyncio.create_task(first_observer())
        second = asyncio.create_task(writer.settle())

        await asyncio.sleep(0)
        os.kill(self.host.process_id, signal.SIGCONT)

        try:
            await asyncio.wait_for(second_started.wait(), 3)
            await second
            self.assertTrue(writer.pending)
            self.assertFalse(first.done())
        finally:
            os.kill(self.host.process_id, signal.SIGCONT)
            await first

        receipt = await writer.finish()

        self.assertEqual(receipt["content_hash"], "sha256:" + hashlib.sha256(b"ab").hexdigest())
        await self.close_calls(calls)
        await workspace.close()

    @staticmethod
    async def _wait_pending(owner):
        for _ in range(500):
            if owner.pending:
                return

            await asyncio.sleep(0.01)

        raise AssertionError("The original source RPC was not retained as pending")
