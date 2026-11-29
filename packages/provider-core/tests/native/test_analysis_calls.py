"""A retained analysis serializes typed calls and retires under its original deadline."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from provider_core.contribution_errors import CallRejected
from provider_core.process_wire import RemoteScienceError
from provider_core.upload_workspace import UploadWorkspace
from provider_core.upload_file import VerifiedUploadFile
from provider_core.hosting import AdmissionCode, DispatchState, ResultConsumption, StartDeadlineExpired
from provider_core.scientific_call import AdmissionRejected
from tests.fakes.uploads import UPLOAD_REF
from tests.fakes.analysis_calls import AnalysisCallsTestCase, AnalysisCallScience, Input, Result
from tests.fakes.scientific_process import witness_events


class AnalysisCallsTests(AnalysisCallsTestCase):
    source_cache = True

    async def acquire_source_workspace(self, calls):
        # These native-only cases qualify cleanup, not API grant or HTTP policy.
        # Use the real installed file writer; API acquisition has its own lane.
        body = b"verified scientific source"
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        membership = SimpleNamespace(members=(SimpleNamespace(upload_ref=UPLOAD_REF),))

        async def acquire(upload_ref, *, workspace, on_verified):
            writer = workspace.incoming_file(expected_bytes=len(body), expected_hash=digest)
            await writer.create()
            await writer.write(body)
            receipt = await writer.finish()
            verified = VerifiedUploadFile("job:example", upload_ref, len(body), digest, receipt["name"])
            on_verified(verified)
            return verified

        uploads = SimpleNamespace(
            job_ref="job:example", observed_membership=membership,
            limits=SimpleNamespace(per_source_bytes=4096, total_bytes=4096),
            inspect=AsyncMock(return_value=membership), _acquire_to=acquire, retire=AsyncMock(),
        )
        workspace = UploadWorkspace(
            calls.source_workspace(expires_at=time.monotonic() + 60),
            uploads=uploads, retirement_seconds=10, retire_readers=calls.close,
        )
        await workspace.open()
        await workspace.inspect()
        await workspace.acquire(UPLOAD_REF)
        return workspace, uploads

    async def test_backend_closed_refusal_does_not_authorize_another_submission(self):
        calls = self.open_calls()
        retirement = await self.host.retire_worker(
            deadline=time.monotonic() + self.host.reader_retirement_seconds,
        )

        self.assertTrue(retirement.settled)

        with self.assertRaises(AdmissionRejected) as first:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        original_submission = calls._last.submission

        self.assertIsNotNone(original_submission)
        self.assertIs(AdmissionCode.CLOSED, first.exception.refusal.code)
        self.assertFalse(calls.last_call_start_deadline_expired)

        with self.assertRaises(AdmissionRejected) as second:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertIs(first.exception, second.exception)
        self.assertIs(original_submission, calls._last.submission)
        self.assertFalse((self.root / "calls").exists())
        self.assertIsNone(calls.unreported_failure)
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_callback_deadline_error_does_not_authorize_handoff_but_allows_a_fresh_call(self):
        calls = self.open_calls()

        def refuse_selection():
            raise StartDeadlineExpired("The caller refused dispatch before the backend received it")

        with self.assertRaises(StartDeadlineExpired):
            await calls.invoke(
                method=AnalysisCallScience.calculate,
                scientific_input=Input(value=2),
                require_execution=refuse_selection,
            )

        self.assertIsNone(calls._last.submission)
        self.assertFalse(calls.last_call_start_deadline_expired)
        self.assertIsNone(calls.unreported_failure)
        self.assertFalse((self.root / "calls").exists())

        result = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertEqual(Result(value=3, process_id=self.host.process_id), result)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_direct_start_deadline_refusal_allows_a_later_call(self):
        calls = self.open_calls()
        loop = asyncio.get_running_loop()

        with self.assertRaises(StartDeadlineExpired) as raised:
            await calls.invoke(
                method=AnalysisCallScience.calculate,
                scientific_input=Input(value=2),
                start_not_after=loop.time() - 1,
            )

        self.assertTrue(calls.last_call_start_deadline_expired)
        self.assertIs(raised.exception, calls.last_failure)
        self.assertIsNone(calls._last.observation)
        self.assertFalse((self.root / "calls").exists())

        result = await calls.invoke(
            method=AnalysisCallScience.calculate,
            scientific_input=Input(value=2),
            start_not_after=loop.time() + 5,
        )

        self.assertEqual(Result(value=3, process_id=self.host.process_id), result)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_deadline_during_analysis_initialization_is_confirmed_unstarted(self):
        calls = self.open_calls()
        (self.root / "hold-analysis-initialization").touch()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 0.5
        invocation = asyncio.create_task(
            calls.invoke(
                method=AnalysisCallScience.calculate,
                scientific_input=Input(value=2),
                start_not_after=deadline,
            )
        )

        started = self.root / "analysis-initialization-started"
        for _ in range(500):
            if started.exists():
                break
            if invocation.done():
                await invocation
            await asyncio.sleep(0.01)

        try:
            self.assertTrue(started.exists(), f"{started=} was not created")
            await asyncio.sleep(max(0, deadline - loop.time()) + 0.01)
        finally:
            # Never leave the test worker blocked if an assertion fails.
            (self.root / "release-analysis-initialization").touch()

        with self.assertRaises(StartDeadlineExpired) as raised:
            await asyncio.wait_for(invocation, timeout=5)

        observation = calls._last.observation
        self.assertIsNotNone(observation)
        self.assertTrue(observation.finished)
        self.assertIs(DispatchState.STARTED, observation.dispatch)
        self.assertIsInstance(observation.failures[0].cause, StartDeadlineExpired)
        self.assertTrue(calls.last_call_start_deadline_expired)
        self.assertIs(raised.exception, calls.last_failure)
        self.assertFalse((self.root / "calls").exists())

        result = await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertEqual(Result(value=3, process_id=self.host.process_id), result)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        retirement = await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
        self.assertTrue(retirement.settled)

    async def test_calculation_raising_start_deadline_does_not_authorize_handoff(self):
        calls = self.open_calls()

        with self.assertRaises(StartDeadlineExpired) as raised:
            await calls.invoke(
                method=AnalysisCallScience.expire_during_calculation,
                scientific_input=Input(value=2),
                start_not_after=asyncio.get_running_loop().time() + 5,
            )

        self.assertFalse(calls.last_call_start_deadline_expired)
        self.assertIs(raised.exception, calls.last_failure)
        with self.assertRaises(StartDeadlineExpired) as repeated:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=3))

        self.assertIs(raised.exception, repeated.exception)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        retirement = await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
        self.assertTrue(retirement.settled)
        self.assertIsNone(calls.unreported_failure)

    async def test_lost_submit_reply_never_replays_an_effect(self):
        calls = self.open_calls()
        # submit() performs a synchronous framed exchange. Release the test
        # worker from another thread after it has observed the completed effect.
        release = self.root / "release-reply"
        timer = threading.Timer(0.25, release.touch)
        timer.start()
        try:
            with self.assertRaises(RemoteScienceError) as raised:
                await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))
        finally:
            timer.join(timeout=5)

        self.assertTrue(release.exists())
        self.assertIsNotNone(calls._last.submission)
        self.assertIsNotNone(calls._last.submission.operation)
        events = [event["event"] for event in witness_events(self.root)]
        self.assertIn("reply_waiting", events)
        self.assertIn("reply_dropped", events)
        self.assertLess(events.index("reply_waiting"), events.index("reply_dropped"))
        self.assertIs(raised.exception, calls.last_failure)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        with self.assertRaises(RemoteScienceError) as repeated:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

        self.assertIs(raised.exception, repeated.exception)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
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

        workspace, api = await self.acquire_source_workspace(calls)
        directory = workspace.directory
        await workspace.retire()

        self.assertFalse(directory.exists())
        self.assertIs(raised.exception, calls.last_failure)
        api.retire.assert_awaited_once()

    async def test_settled_workspace_deletes_sources_after_result_codec_failure(self):
        calls = self.open_calls()

        with self.assertRaises(CallRejected) as raised:
            await calls.invoke(method=AnalysisCallScience.codec_rejection, scientific_input=Input(value=1))

        workspace, api = await self.acquire_source_workspace(calls)
        directory = workspace.directory
        await workspace.retire()

        self.assertFalse(directory.exists())
        self.assertIs(raised.exception, calls.last_failure)
        api.retire.assert_awaited_once()

    async def test_uncertain_upload_close_retires_process_before_workspace_unlinks(self):
        calls = self.open_calls()
        workspace, _api = await self.acquire_source_workspace(calls)
        files = workspace.selection((UPLOAD_REF,))
        directory = workspace.directory
        worker_pid = self.host.process_id

        with self.assertRaises(RemoteScienceError) as raised:
            await calls.invoke(
                method=AnalysisCallScience.uncertain_upload_close,
                scientific_input=files,
                require_execution=lambda: workspace.require_available(selection=files),
            )

        self.assertEqual("provider_core.upload_file.UploadFileReadFailed", raised.exception.remote_type)
        self.assertIs(raised.exception, calls.last_failure)
        self.assertTrue(directory.exists())
        os.kill(worker_pid, 0)

        await workspace.retire()

        with self.assertRaises(ProcessLookupError):
            os.kill(worker_pid, 0)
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
        self.assertIsNone(calls.unreported_failure)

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
        queued = asyncio.create_task(
            calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=5)),
        )
        await asyncio.sleep(0)
        self.assertFalse(queued.done())
        call.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await call

        deadline = time.monotonic() + 8
        observation = await calls.close(deadline=deadline)

        with self.assertRaises(AdmissionRejected) as refused:
            await queued

        self.assertIs(AdmissionCode.CLOSED, refused.exception.refusal.code)

        self.assertTrue(observation.settled)
        self.assertLess(time.monotonic(), deadline)
        self.assertTrue(self.host.retired)
        self.assertTrue(self.session.retirement.scratch_released)
        self.assertEqual(-signal.SIGKILL, self.session.retirement.returncode)
        self.assertFalse((self.root / "effect").exists())
        self.assertIsNotNone(calls.last_failure)
        self.assertIs(calls.last_failure, calls.unreported_failure)

        with self.assertRaises(AdmissionRejected) as closed:
            await calls.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=5))

        self.assertIs(AdmissionCode.CLOSED, closed.exception.refusal.code)
        self.assertEqual("1", (self.root / "calls").read_text(encoding="ascii"))


if __name__ == "__main__":
    unittest.main()
