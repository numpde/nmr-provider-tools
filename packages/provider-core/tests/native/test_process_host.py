"""Exercise scientific request ownership and native acquisition preflight."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
import socket
import tempfile
import time
import traceback
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.hosting import (
    AcceptanceState,
    AdmissionCode,
    CleanupObservation,
    DispatchState,
    Failure,
    Invocation,
    NotAdmitted,
    Observation,
    OperationPolicy,
    Outcome,
    ResourceState,
    ResultRef,
    ResultState,
    StartDeadlineExpired,
    observe_cleanup,
    observe_completion,
)

from provider_core._process_analysis import _ProcessAnalysis, _ProcessOperation
from provider_core._process_channel import _Channel
from provider_core.process_host import ProcessExecutionHost

from provider_core.process_wire import (
    MAX_PAYLOAD_BYTES,
    RemoteScienceError,
    decode_frame,
    frame,
    receive,
    receive_async,
    send,
    send_async,
)

from provider_core.runner_session import Retirement, RunnerSession
from provider_core.scientific import Contribution, HostedContribution, operation


@dataclass(frozen=True, slots=True, kw_only=True)
class Number:
    value: int


class DeclaredScience(Contribution):
    @operation()
    def calculate(self, *, number: Number) -> Number:
        return number


class ProcessChannelTests(unittest.TestCase):
    def test_local_framing_failure_sends_nothing_and_preserves_channel(self):
        (parent_science_socket, peer_science_socket) = socket.socketpair()

        self.addCleanup(parent_science_socket.close)
        self.addCleanup(peer_science_socket.close)

        channel = _Channel(parent_science_socket)

        with self.assertRaises(expected_exception=TypeError):
            channel.exchange({"action": "submit", "unsupported": object()})

        self.assertIsNone(obj=channel.failure)

        peer_science_socket.settimeout(0.01)

        with self.assertRaises(expected_exception=TimeoutError):
            peer_science_socket.recv(1)

    def test_configured_exchange_allowance_bounds_a_real_channel_read(self):
        (parent_science_socket, peer_science_socket) = socket.socketpair()

        self.addCleanup(parent_science_socket.close)
        self.addCleanup(peer_science_socket.close)

        channel = _Channel(parent_science_socket, exchange_seconds=0.025)

        with self.assertRaises(RemoteScienceError) as raised:
            channel.exchange({"action": "probe"})

        self.assertIsInstance(raised.exception.__cause__, TimeoutError)
        self.assertIsNotNone(channel.failure)


class RunnerSessionCleanupTests(unittest.TestCase):
    def test_socket_cleanup_attempts_each_endpoint_and_keeps_independent_failures(self) -> None:
        """One endpoint's failure cannot skip another close or hide its failure."""
        close_socket = socket.socket.close

        def close_with_failure(
            channel: socket.socket,
            *,
            close_failures: dict[socket.socket, BaseException],
        ) -> None:
            close_socket(channel)

            if channel in close_failures:
                raise close_failures[channel]

        for error_types in (
            (OSError, None),
            (None, OSError),
            (OSError, OSError),
            (asyncio.CancelledError, OSError),
        ):
            with self.subTest(error_types=error_types):
                session = RunnerSession(
                    "unused.sock",
                    role="scientific-test",
                    expected_lock_identity=(0, 0),
                    startup_seconds=2,
                    retirement_seconds=2,
                )

                session.science = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

                self.addCleanup(session.control.close)
                self.addCleanup(session.science.close)
                endpoints = {"science": session.science, "control": session.control}

                close_failures = {
                    channel: error_type(f"{endpoint_name=} close failed after releasing its descriptor")
                    for ((endpoint_name, channel), error_type) in zip(endpoints.items(), error_types, strict=True)
                    if error_type is not None
                }

                with (
                    patch.object(
                        socket.socket,
                        "close",
                        autospec=True,
                        side_effect=partial(close_with_failure, close_failures=close_failures),
                    ),
                    self.assertRaises(BaseException) as raised,
                ):
                    session.close()

                for (endpoint_name, channel) in endpoints.items():
                    self.assertEqual(
                        -1,
                        channel.fileno(),
                        f"{endpoint_name=} should release its descriptor despite an independent close failure",
                    )

                expected_causes = tuple(close_failures.values())

                if len(expected_causes) == 1:
                    self.assertIs(expected_causes[0], raised.exception)
                else:
                    self.assertIsInstance(raised.exception, BaseExceptionGroup)
                    self.assertEqual(expected_causes, raised.exception.exceptions)


class ProcessHostTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_session_binds_the_configured_exchange_allowance_to_its_channel(self):
        with tempfile.TemporaryDirectory(prefix="scientific-host-preflight-") as temporary_root:
            session = RunnerSession(
                Path(temporary_root) / "unused.sock",
                role="scientific-test",
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            self.addCleanup(session.close)
            self.addCleanup(session.control.close)
            (session.science, peer_science_socket) = socket.socketpair()

            self.addCleanup(peer_science_socket.close)

            host = ProcessExecutionHost(
                session=session,
                input_bytes=4096,
                result_bytes=4096,
                state_values=2,
                progress_records=1,
                initialization_seconds=2,
                retirement_seconds=2,
                control_exchange_seconds=0.025,
            )

            self.addCleanup(host.exchange_executor.shutdown, wait=True)

            class Native:
                async def connect(self, *, wait_seconds):
                    return None

            declaration = HostedContribution(
                contribution=None,
                contribution_type=DeclaredScience,
                host="started-host",
                allocation_name="started-allocation",
                requirements=frozenset(),
            )

            host.native = Native()

            async def acknowledge_start(_message, *, seconds, accept):
                return accept(
                    {
                        "allocation": declaration.allocation,
                        "binding_revision": declaration.description.binding_revision,
                        "process_id": 123,
                        "source_cache_available": False,
                    }
                )

            with patch.object(host, "_exchange_async", new=AsyncMock(side_effect=acknowledge_start)):
                await host._start_session({}, declaration, time.monotonic() + 2)

            self.assertEqual(host.channel.exchange_seconds, 0.025)

            with self.assertRaises(RemoteScienceError) as raised:
                await host._exchange_async({"action": "probe"})

            self.assertIsInstance(raised.exception.__cause__, TimeoutError)

    async def test_local_contribution_class_is_refused_before_native_acquisition(self):
        class LocalContribution(Contribution):
            pass

        with tempfile.TemporaryDirectory(prefix="scientific-host-preflight-") as temporary_root:
            session = RunnerSession(
                Path(temporary_root) / "unused.sock",
                role="scientific-test",
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            async with ProcessExecutionHost(
                session=session,
                input_bytes=4096,
                result_bytes=4096,
                state_values=2,
                progress_records=1,
                initialization_seconds=2,
                retirement_seconds=2,
            ) as host:
                with self.assertRaises(expected_exception=ValueError):
                    await host.start(
                        contribution_type=LocalContribution,
                        constructor="provider_core.scientific:Contribution",
                        startup={},
                        requirements=frozenset(),
                    )

                self.assertFalse(expr=session.control_connected)
                self.assertFalse(expr=session._connect_started)
                self.assertIsNone(obj=session.operation)
                self.assertIsNone(obj=session.science)
                self.assertIsNone(obj=host.channel)

            self.assertEqual(first=-1, second=session.control.fileno())


class ProcessOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="scientific-host-channel-")

        self.session = RunnerSession(
            Path(self.temporary.name) / "unused.sock",
            role="scientific-test",
            expected_lock_identity=(0, 0),
            startup_seconds=2,
            retirement_seconds=2,
        )

        self.host = ProcessExecutionHost(
            session=self.session,
            input_bytes=4096,
            result_bytes=4096,
            state_values=2,
            progress_records=1,
            initialization_seconds=2,
            retirement_seconds=2,
        )

        (self.parent_science_socket, self.peer_science_socket) = socket.socketpair()
        self.host.channel = _Channel(self.parent_science_socket)

        self.host.hosted = HostedContribution(
            contribution=None,
            contribution_type=DeclaredScience,
            host="test-host",
            allocation_name="test-allocation",
            requirements=frozenset(),
        )

        self.analysis = _ProcessAnalysis(self.host, reporting=self.host.load_reporting())

        self.host.active_analysis = self.analysis

        self.invocation = Invocation(
            target=self.host.hosted.reference(method=DeclaredScience.calculate),
            payload=b'{"value": 1}',
            states={},
            reservation=self.analysis.reservation_ref,
            policy=OperationPolicy(5, 5, 5, 1024, 1024),
        )

    async def asyncTearDown(self):
        self.peer_science_socket.close()

        if self.host.cleanups:
            await asyncio.gather(*tuple(self.host.cleanups), return_exceptions=True)

        if self.host.exchanges:
            await asyncio.gather(*tuple(self.host.exchanges), return_exceptions=True)

        self.parent_science_socket.close()
        self.host.exchange_executor.shutdown(wait=True)
        self.session.close()
        self.temporary.cleanup()

    async def test_known_start_expiry_preserves_nonadmission_and_the_channel(self):
        expired = replace(self.invocation, start_not_after=time.monotonic() - 1)

        def refuse_expired_start():
            command = receive(self.peer_science_socket, deadline=time.monotonic() + 5)

            send(
                sock=self.peer_science_socket,
                sdk_value={"ok": False, "error": StartDeadlineExpired("The worker's start window expired")},
            )

            return command["invocation"]

        with ThreadPoolExecutor(max_workers=1) as peer_executor:
            received = peer_executor.submit(refuse_expired_start)

            with self.assertRaises(expected_exception=StartDeadlineExpired):
                self.analysis.submit(expired)

            self.assertEqual(first=expired, second=received.result(timeout=5))

        self.assertEqual(first={}, second=self.analysis.operations)
        self.assertIsNone(obj=self.host.channel.failure)

        def admit_fresh_start():
            command = receive(self.peer_science_socket, deadline=time.monotonic() + 5)
            original = self.analysis.operations[command["invocation"].operation_id]

            send(self.peer_science_socket, {"ok": True, "value": {"operation": original.reference}})

            return original

        with ThreadPoolExecutor(max_workers=1) as peer_executor:
            admitted = peer_executor.submit(admit_fresh_start)
            original = self.analysis.submit(self.invocation)

            self.assertIs(expr1=original, expr2=admitted.result(timeout=5))

        self.assertTrue(expr=original.acknowledged)
        self.assertIsNone(obj=self.host.channel.failure)

    async def test_submission_owns_work_before_peer_receipt_and_never_repeats_bad_acknowledgement(self):
        unsupported = replace(
            self.invocation,
            policy=replace(self.invocation.policy, reject_encoded_result_over_bytes=MAX_PAYLOAD_BYTES + 1),
        )

        refusal = self.analysis.submit(unsupported)

        self.assertIs(expr1=NotAdmitted, expr2=type(refusal))
        self.assertIs(expr1=AdmissionCode.UNSUPPORTED, expr2=refusal.code)

        wrong_operation_identity = "another-operation:" + ("x" * 65536)

        def reply_with_wrong_identity():
            worker_command = receive(self.peer_science_socket, deadline=time.monotonic() + 5)
            owned_at_receipt = self.analysis.operations[worker_command["invocation"].operation_id]

            send(self.peer_science_socket, {"ok": True, "value": {"operation": wrong_operation_identity}})

            return owned_at_receipt

        with ThreadPoolExecutor(max_workers=1) as peer_executor:
            peer_receipt = peer_executor.submit(reply_with_wrong_identity)
            original = self.analysis.submit(self.invocation)

            self.assertIs(expr1=original, expr2=peer_receipt.result(timeout=5))

        self.assertIs(expr1=original, expr2=self.analysis.submit(self.invocation))
        self.assertIsNotNone(obj=self.host.channel.failure)

        self.peer_science_socket.setblocking(False)

        try:
            additional_bytes = self.peer_science_socket.recv(1)
        except BlockingIOError:
            additional_bytes = b""

        self.assertEqual(first=b"", second=additional_bytes)

        uncertain = await original.observe(after=None, wait_seconds=0)

        self.assertIs(expr1=AcceptanceState.UNCERTAIN, expr2=uncertain.acceptance)
        self.assertIs(expr1=DispatchState.UNKNOWN, expr2=uncertain.dispatch)
        self.assertFalse(expr=uncertain.finished)
        self.assertIsNone(obj=uncertain.outcome)
        self.assertEqual(first=1, second=len(uncertain.failures))

        # Render the real retained failure chain; a malformed reply must not fill logs with its identifier
        rendered_failure = "".join(traceback.format_exception(uncertain.failures[0].cause))

        self.assertLess(a=len(rendered_failure), b=8192)

        with self.assertRaises(expected_exception=RemoteScienceError):
            await observe_completion(operation=original)

        # This socket test supplies native evidence only to exercise projection;
        # the actual-child lifecycle suite separately owns the retirement proof.
        self.session.retirement = Retirement(returncode=-9, scratch_released=True, reason="exited")

        self.host.retired = True
        retired = await original.observe(after=uncertain.revision, wait_seconds=1)

        self.assertTrue(expr=retired.finished)
        self.assertIs(expr1=AcceptanceState.UNCERTAIN, expr2=retired.acceptance)
        self.assertIs(expr1=DispatchState.UNKNOWN, expr2=retired.dispatch)
        self.assertIsNone(obj=retired.outcome)
        self.assertIs(expr1=ResourceState.RELEASED, expr2=retired.resources)
        self.assertEqual(first=uncertain.failures, second=retired.failures)
        self.assertLess(a=uncertain.revision, b=retired.revision)
        self.assertEqual(first=retired, second=await original.observe(after=None, wait_seconds=0))

    async def test_zero_wait_reports_known_read_failure_without_erasing_scientific_success(self):
        self.peer_science_socket.setblocking(False)
        original = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        result_ref = ResultRef(original.reference, "known-result")

        completed = replace(
            original._snapshot(),
            revision=2,
            dispatch=DispatchState.STARTED,
            finished=True,
            outcome=Outcome.SUCCEEDED,
            result_state=ResultState.AVAILABLE,
            result=result_ref,
            resources=ResourceState.OCCUPIED,
        )

        original._publish(completed)
        reading = asyncio.create_task(original.read_result(result_ref))
        command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="read_result", second=command["action"])
        self.peer_science_socket.close()

        with self.assertRaises(expected_exception=RemoteScienceError):
            await asyncio.wait_for(reading, timeout=5)

        observed = await observe_completion(operation=original)

        self.assertIs(expr1=Outcome.SUCCEEDED, expr2=observed.outcome)
        self.assertEqual(first=result_ref, second=observed.result)
        self.assertIs(expr1=ResultState.AVAILABLE, expr2=observed.result_state)
        self.assertEqual(first="backend", second=observed.failures[-1].phase)

        with self.assertRaises(expected_exception=RemoteScienceError):
            observed.require_result()

        self.assertEqual(first=observed, second=await original.observe(after=None, wait_seconds=0))
        self.assertIsNone(obj=original.observation_task)

    async def test_native_exit_expires_result_authority_for_every_observation_wait(self):
        self.peer_science_socket.setblocking(False)
        original = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        result_ref = ResultRef(original.reference, "known-result")

        completed = replace(
            original._snapshot(),
            revision=2,
            dispatch=DispatchState.STARTED,
            finished=True,
            outcome=Outcome.SUCCEEDED,
            result_state=ResultState.AVAILABLE,
            result=result_ref,
            resources=ResourceState.OCCUPIED,
        )

        original._publish(completed)
        self.session.retirement = Retirement(returncode=0, scratch_released=True, reason="exited")
        self.host.draining = True
        exited = await original.observe(after=completed.revision, wait_seconds=1)

        self.assertIs(expr1=Outcome.SUCCEEDED, expr2=exited.outcome)
        self.assertIs(expr1=ResultState.RELEASED, expr2=exited.result_state)
        self.assertIs(expr1=ResourceState.UNKNOWN, expr2=exited.resources)
        self.assertEqual(first=(), second=exited.failures)

        # Native receipt and completion of the parent's own I/O joins are
        # separate facts. Only their host owner publishes final retirement.
        self.host.retired = True

        retired = await original.observe(after=exited.revision, wait_seconds=0)

        self.assertIs(expr1=ResourceState.RELEASED, expr2=retired.resources)
        self.assertLess(a=exited.revision, b=retired.revision)
        self.assertEqual(first=(), second=retired.failures)

        for wait_seconds in (0, 1):
            with self.subTest(wait_seconds=wait_seconds):
                self.assertEqual(first=retired, second=await original.observe(after=None, wait_seconds=wait_seconds))

        with self.assertRaises(expected_exception=RuntimeError):
            retired.require_result()

        with self.assertRaises(expected_exception=ValueError):
            await original.read_result(result_ref)

        self.assertIsNone(obj=original.observation_task)

        with self.assertRaises(expected_exception=BlockingIOError):
            self.peer_science_socket.recv(1)

    async def test_equal_child_revisions_preserve_new_facts_and_identical_failure_identity(self):
        original = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        pending = original._snapshot()

        original._publish(pending)

        # The embedded executor can adopt scientific output before encoding
        # completes and its event-loop completion callback advances the revision.
        succeeded = replace(pending, dispatch=DispatchState.STARTED, outcome=Outcome.SUCCEEDED)

        observed_success = original._publish(succeeded)

        self.assertIs(expr1=Outcome.SUCCEEDED, expr2=observed_success.outcome)
        self.assertLess(a=pending.revision, b=observed_success.revision)

        encoding_failed = replace(
            succeeded,
            finished=True,
            result_state=ResultState.ENCODING_FAILED,
            failures=(Failure("result_encoding", ValueError("Scientific output could not be encoded")),),
        )

        first_reply = decode_frame(frame(encoding_failed)[4:])
        repeated_reply = decode_frame(frame(encoding_failed)[4:])

        self.assertIsNot(expr1=first_reply.failures[0].cause, expr2=repeated_reply.failures[0].cause)
        first = original._publish(first_reply)
        repeated = original._publish(repeated_reply)

        self.assertIs(expr1=first, expr2=repeated)
        self.assertIs(expr1=first.failures[0].cause, expr2=repeated.failures[0].cause)

        transport_failure = OSError("Scientific channel was lost")

        self.host.channel.fail(transport_failure)
        unavailable = await original.observe(after=None, wait_seconds=0)

        late = original._publish(
            replace(repeated_reply, revision=repeated_reply.revision + 1, resources=ResourceState.RELEASED)
        )

        self.assertIs(expr1=Outcome.SUCCEEDED, expr2=late.outcome)
        self.assertEqual(first=unavailable.failures, second=late.failures)
        self.assertIs(expr1=ResourceState.RELEASED, expr2=late.resources)
        self.assertLess(a=unavailable.revision, b=late.revision)
        self.assertEqual(first=late, second=await original.observe(after=None, wait_seconds=0))

    async def test_close_starts_without_observation_and_survives_cancelled_observer(self):
        self.peer_science_socket.setblocking(False)

        cleanup = self.analysis.close()
        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="close_analysis", second=worker_command["action"])

        observing = asyncio.Event()

        async def observe_original_cleanup():
            observing.set()

            return await observe_cleanup(cleanup)

        observer = asyncio.create_task(observe_original_cleanup())

        await observing.wait()
        observer.cancel()

        with self.assertRaises(expected_exception=asyncio.CancelledError):
            await observer

        self.assertFalse(expr=cleanup.task.done())

        await send_async(
            self.peer_science_socket,
            {
                "ok": True,
                "value": CleanupObservation(1, True, False, ()),
            },
        )

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="forget_analysis", second=worker_command["action"])

        await send_async(self.peer_science_socket, {"ok": True, "value": None})
        await asyncio.wait_for(asyncio.shield(cleanup.task), timeout=5)

        observed = await cleanup.observe(after=None, wait_seconds=0)

        self.assertTrue(expr=observed.settled)
        self.assertEqual(first=(), second=observed.failures)
        self.assertIs(expr1=cleanup, expr2=self.analysis.close())
        self.assertIsNone(obj=self.host.active_analysis)

    async def test_close_and_release_transfer_final_evidence_after_original_observation(self):
        self.peer_science_socket.setblocking(False)

        original = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        self.analysis.operations[self.invocation.operation_id] = original
        result_ref = ResultRef(original.reference, "known-result")

        completed = Observation(
            operation=original.reference,
            target=self.invocation.target,
            revision=2,
            acceptance=AcceptanceState.OWNED,
            dispatch=DispatchState.STARTED,
            finished=True,
            outcome=Outcome.SUCCEEDED,
            result_state=ResultState.AVAILABLE,
            result=result_ref,
            states=(),
            progress=(),
            progress_dropped=0,
            failures=(),
            stop_requested=False,
            allowance_expired=False,
            resources=ResourceState.OCCUPIED,
        )

        original._publish(completed)

        # Hold an original reply while both cleanup owners are created. Their
        # ordering must drain that exchange without making it wait for them.
        earlier_observer = asyncio.create_task(original.observe(after=None, wait_seconds=5))

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="observe", second=worker_command["action"])

        release = original.release_result(result_ref)
        cleanup = self.analysis.close()

        await send_async(self.peer_science_socket, {"ok": True, "value": completed})
        self.assertEqual(first=completed, second=await asyncio.wait_for(earlier_observer, timeout=5))

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="release_result", second=worker_command["action"])

        later_started = asyncio.Event()

        async def observe_after_close():
            later_started.set()

            return await original.observe(after=None, wait_seconds=5)

        later_observer = asyncio.create_task(observe_after_close())

        await later_started.wait()
        self.assertFalse(expr=later_observer.done())

        released = replace(completed, revision=3, result_state=ResultState.RELEASED)

        await send_async(
            self.peer_science_socket,
            {
                "ok": True,
                "value": {"cleanup": CleanupObservation(1, True, False, ()), "operation": released},
            },
        )

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="close_analysis", second=worker_command["action"])

        await send_async(self.peer_science_socket, {"ok": True, "value": CleanupObservation(2, True, False, ())})

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="observe", second=worker_command["action"])

        final = replace(released, revision=4, resources=ResourceState.RELEASED)

        await send_async(self.peer_science_socket, {"ok": True, "value": final})

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="forget_analysis", second=worker_command["action"])

        await send_async(self.peer_science_socket, {"ok": True, "value": None})

        self.assertEqual(first=final, second=await asyncio.wait_for(later_observer, timeout=5))
        self.assertTrue(expr=(await observe_cleanup(release)).settled)
        self.assertTrue(expr=(await observe_cleanup(cleanup)).settled)
        self.assertEqual(first=final, second=await original.observe(after=None, wait_seconds=0))
        self.assertIsNone(obj=self.host.active_analysis)
        self.assertIsNone(obj=self.host.channel.failure)

        with self.assertRaises(expected_exception=BlockingIOError):
            self.peer_science_socket.recv(1)

    async def test_zero_wait_returns_pending_facts_without_abandoning_the_remote_reply(self):
        self.peer_science_socket.setblocking(False)

        operation = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        self.analysis.operations[self.invocation.operation_id] = operation

        # No peer reply is available. Zero-wait observation must nevertheless
        # return; the original remote request must remain owned.
        initial = await asyncio.wait_for(
            operation.observe(after=None, wait_seconds=0),
            timeout=0.5,
        )

        self.assertEqual(first=0, second=initial.revision)
        self.assertIs(expr1=AcceptanceState.OWNED, expr2=initial.acceptance)
        self.assertIs(expr1=DispatchState.UNKNOWN, expr2=initial.dispatch)
        self.assertFalse(expr=initial.finished)

        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="observe", second=worker_command["action"])

        # A bounded later observer is also free to leave while the reply is
        # delayed; neither call sends another request.
        still_pending = await asyncio.wait_for(
            operation.observe(after=initial.revision, wait_seconds=0.01),
            timeout=0.5,
        )

        self.assertEqual(first=initial, second=still_pending)
        self.assertIsNotNone(obj=operation.observation_task)
        self.assertFalse(expr=operation.observation_task.done())

        completed = replace(
            initial,
            revision=1,
            finished=True,
            outcome=Outcome.REJECTED,
        )

        await send_async(self.peer_science_socket, {"ok": True, "value": completed})

        observed = await operation.observe(after=initial.revision, wait_seconds=1)

        self.assertEqual(first=completed, second=observed)
        self.assertIsNone(obj=self.host.channel.failure)

        with self.assertRaises(expected_exception=BlockingIOError):
            self.peer_science_socket.recv(1)

        with self.assertRaisesRegex(expected_exception=ValueError, expected_regex="cursor"):
            await operation.observe(after=observed.revision + 1, wait_seconds=0)

    async def test_cancelled_observation_retains_reply_before_subsequent_channel_loss(self):
        self.peer_science_socket.setblocking(False)

        original = _ProcessOperation(self.analysis, self.invocation, acknowledged=True)
        self.analysis.operations[self.invocation.operation_id] = original
        observer = asyncio.create_task(original.observe(after=None, wait_seconds=5))
        worker_command = await asyncio.wait_for(receive_async(self.peer_science_socket), timeout=5)

        self.assertEqual(first="observe", second=worker_command["action"])

        observer.cancel()

        with self.assertRaises(expected_exception=asyncio.CancelledError):
            await observer

        result_ref = ResultRef(original.reference, "known-result")

        completed = Observation(
            operation=original.reference,
            target=self.invocation.target,
            revision=2,
            acceptance=AcceptanceState.OWNED,
            dispatch=DispatchState.STARTED,
            finished=True,
            outcome=Outcome.SUCCEEDED,
            result_state=ResultState.AVAILABLE,
            result=result_ref,
            states=(),
            progress=(),
            progress_dropped=0,
            failures=(),
            stop_requested=False,
            allowance_expired=False,
            resources=ResourceState.OCCUPIED,
        )

        await send_async(self.peer_science_socket, {"ok": True, "value": completed})
        await asyncio.wait_for(asyncio.shield(original.observation_task), timeout=5)
        self.peer_science_socket.close()

        observed = await original.observe(after=None, wait_seconds=5)

        self.assertIs(expr1=Outcome.SUCCEEDED, expr2=observed.outcome)
        self.assertEqual(first=result_ref, second=observed.result)
        self.assertIs(expr1=ResultState.AVAILABLE, expr2=observed.result_state)
        self.assertEqual(first="backend", second=observed.failures[-1].phase)


if __name__ == "__main__":
    unittest.main()
