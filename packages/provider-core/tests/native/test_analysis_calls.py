"""A retained analysis serializes typed calls and retires under its original deadline."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.analysis_calls import AnalysisCalls
from provider_core.contribution_errors import CallRejected
from provider_core.hosting import OperationPolicy, ResultConsumption
from provider_core.process_host import ProcessExecutionHost
from provider_core.process_wire import RemoteScienceError
from provider_core.runner_session import RunnerSession
from provider_core.upload_workspace import UploadWorkspace
from tests.fakes.analysis_calls import AnalysisCallScience, Input, Result
from tests.fakes.runner import RunningSupervisor


class AnalysisCallsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="analysis-calls-")))
        worker = Path(__file__).parent.parent / "fakes/scientific_process_worker.py"
        runner = RunningSupervisor(
            operation_seconds=None,
            role="analysis-calls",
            worker_argv=(sys.executable, "-I", "-B", str(worker)),
            environment={
                "PROVIDER_CORE_IN_CONTAINER": os.environ["PROVIDER_CORE_IN_CONTAINER"],
                "SCIENTIFIC_PROCESS_IGNORE_TERM": (
                    "1"
                    if self._testMethodName in (
                        "test_close_retires_a_blocked_original_call_before_joining_it",
                        "test_uncertain_upload_close_retires_process_before_workspace_unlinks",
                    ) else "0"
                ),
            },
        )
        self.addCleanup(runner.close)
        self.session = runner.session(startup_seconds=5, retirement_seconds=4)
        self.addCleanup(self.session.close)
        self.host = ProcessExecutionHost(
            session=self.session,
            input_bytes=4096,
            result_bytes=4096,
            state_values=1,
            progress_records=1,
            initialization_seconds=5,
            retirement_seconds=1,
        )
        self.addAsyncCleanup(self.retire_host)
        self.contribution = await self.host.start(
            contribution_type=AnalysisCallScience,
            constructor="tests.fakes.analysis_calls:construct",
            startup={
                "root": str(self.root),
                "witness_directory": str(self.root),
                "scenario": "analysis-calls",
            },
            requirements=frozenset(),
        )
        self.policy = OperationPolicy(
            queue_stop_request_seconds=5,
            execution_stop_request_seconds=5,
            cleanup_overdue_flag_seconds=2,
            reject_encoded_input_over_bytes=1024,
            reject_encoded_result_over_bytes=1024,
        )

    async def retire_host(self):
        if not self.host.retiring:
            await self.host.__aexit__(None, None, None)

        if self.host.retirement is not None:
            observation = await self.host.retirement.observe(after=None, wait_seconds=0)

            while not observation.settled:
                observation = await self.host.retirement.observe(
                    after=observation.revision,
                    wait_seconds=1,
                )

    def open_calls(self):
        return AnalysisCalls(host=self.host, contribution=self.contribution, operation_policy=self.policy)

    async def test_success_releases_exact_results_and_reuses_one_analysis(self):
        calls = self.open_calls()

        first = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=4))
        self.assertEqual(Result(value=5, process_id=self.host.process_id), first)
        self.assertIsNotNone(calls._last.consumption.release)

        second = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=8))
        self.assertEqual(Result(value=10, process_id=self.host.process_id), second)
        self.assertIsNotNone(calls._last.consumption.release)

        observation = await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
        self.assertTrue(observation.settled)
        self.assertFalse(self.host.retiring)
        self.assertIsNone(self.host.active_analysis)

    async def test_observed_calculation_rejection_allows_one_corrected_call(self):
        calls = self.open_calls()

        with self.assertRaises(CallRejected) as raised:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=-1))

        self.assertEqual("input_rejected", raised.exception.code)
        result = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))
        self.assertEqual(Result(value=4, process_id=self.host.process_id), result)
        self.assertIsNotNone(calls._last.consumption.release)

        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_settled_workspace_deletes_sources_after_calculation_rejection(self):
        calls = self.open_calls()

        with self.assertRaises(CallRejected) as raised:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=-1))

        directory = self.root / "rejected-input-sources"
        uploads = SimpleNamespace(retire=AsyncMock())

        async def retire_readers(*, deadline):
            await calls.close(deadline=deadline)

        workspace = UploadWorkspace(
            directory,
            uploads=uploads,
            expires_at=time.monotonic() + 60,
            retirement_seconds=10,
            file_retirement_seconds=1,
            retire_readers=retire_readers,
        )
        workspace.open()
        (directory / "member.jdx").write_bytes(b"private input")

        await workspace.retire()

        self.assertFalse(directory.exists())
        self.assertIs(raised.exception, calls.last_failure)
        uploads.retire.assert_awaited_once()

    async def test_settled_workspace_deletes_sources_after_result_codec_failure(self):
        calls = self.open_calls()

        with self.assertRaises(CallRejected) as raised:
            await calls.invoke(method=AnalysisCallScience.codec_rejection, scientific_input=Input(value=1))

        directory = self.root / "codec-failure-sources"
        uploads = SimpleNamespace(retire=AsyncMock())

        async def retire_readers(*, deadline):
            await calls.close(deadline=deadline)

        workspace = UploadWorkspace(
            directory,
            uploads=uploads,
            expires_at=time.monotonic() + 60,
            retirement_seconds=10,
            file_retirement_seconds=1,
            retire_readers=retire_readers,
        )
        workspace.open()
        (directory / "member.jdx").write_bytes(b"private input")

        await workspace.retire()

        self.assertFalse(directory.exists())
        self.assertIs(raised.exception, calls.last_failure)
        uploads.retire.assert_awaited_once()

    async def test_uncertain_upload_close_retires_process_before_workspace_unlinks(self):
        calls = self.open_calls()
        directory = self.root / "uncertain-source"
        uploads = SimpleNamespace()

        async def retire_readers(*, deadline):
            await calls.close(deadline=deadline)

        async def retire_uploads():
            pid = int((self.root / "reader_pid").read_text(encoding="ascii"))

            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

            self.assertTrue(directory.exists())

        uploads.retire = retire_uploads
        workspace = UploadWorkspace(
            directory,
            uploads=uploads,
            expires_at=time.monotonic() + 60,
            retirement_seconds=10,
            file_retirement_seconds=1,
            retire_readers=retire_readers,
        )
        workspace.open()
        (directory / "member.jdx").write_bytes(b"verified scientific source")

        with self.assertRaises(RemoteScienceError) as raised:
            await calls.invoke(
                method=AnalysisCallScience.uncertain_upload_close,
                scientific_input=Input(value=1),
            )

        self.assertEqual("provider_core.upload_file.UploadFileReadFailed", raised.exception.remote_type)
        self.assertIs(raised.exception, calls.last_failure)

        await workspace.retire()

        self.assertTrue(self.host.retired)
        self.assertTrue(self.session.retirement.scratch_released)
        self.assertFalse(directory.exists())

    async def test_result_codec_rejection_does_not_authorize_another_call(self):
        calls = self.open_calls()

        with self.assertRaises(CallRejected) as raised:
            await calls.invoke(method=AnalysisCallScience.codec_rejection, scientific_input=Input(value=1))

        self.assertIs(raised.exception, calls.last_failure)
        with self.assertRaises(CallRejected) as repeated:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertIs(raised.exception, repeated.exception)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        observation = await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
        self.assertTrue(observation.settled)
        self.assertIs(raised.exception, calls.last_failure)

    async def test_analysis_close_disposes_a_decoded_result_before_release_request(self):
        calls = self.open_calls()
        acceptance_returned = asyncio.Event()
        allow_release_request = asyncio.Event()
        readers_retired = asyncio.Event()
        original_acceptance = ResultConsumption.wait_for_acceptance
        original_retire = self.host.retire_readers

        async def hold_before_release(consumption):
            await original_acceptance(consumption)
            acceptance_returned.set()
            await allow_release_request.wait()

        async def observe_retirement(*, analysis, deadline):
            observation = await original_retire(analysis=analysis, deadline=deadline)
            readers_retired.set()
            return observation

        invocation = asyncio.create_task(
            calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2)),
        )

        with (
            patch.object(ResultConsumption, "wait_for_acceptance", hold_before_release),
            patch.object(self.host, "retire_readers", observe_retirement),
        ):
            await asyncio.wait_for(acceptance_returned.wait(), timeout=5)
            close = asyncio.create_task(calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds))
            await asyncio.wait_for(readers_retired.wait(), timeout=5)
            allow_release_request.set()
            observation = await asyncio.wait_for(close, timeout=5)

        self.assertTrue(observation.settled)
        self.assertIsNone(self.host.active_analysis)
        self.assertIsNotNone(calls.last_failure)

        with self.assertRaises(ValueError):
            await invocation

    async def test_close_retires_a_blocked_original_call_before_joining_it(self):
        calls = self.open_calls()
        call = asyncio.create_task(
            calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=3)),
        )

        started = self.root / "calculation_started"

        for _ in range(500):
            if started.exists():
                break

            if call.done():
                await call

            await asyncio.sleep(0.01)

        self.assertTrue(started.exists(), f"{started=} was not created; {call.done()=}")
        call.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await call

        deadline = time.monotonic() + 8
        observation = await calls.close(deadline=deadline)

        self.assertTrue(observation.settled)
        self.assertLess(time.monotonic(), deadline)
        self.assertTrue(self.host.retired)
        self.assertTrue(self.session.retirement.scratch_released)
        self.assertEqual(-signal.SIGKILL, self.session.retirement.returncode)
        self.assertFalse((self.root / "effect").exists())
        self.assertIsNotNone(calls.last_failure)

        with self.assertRaisesRegex(RuntimeError, "closed"):
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=5))

        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))


if __name__ == "__main__":
    unittest.main()
