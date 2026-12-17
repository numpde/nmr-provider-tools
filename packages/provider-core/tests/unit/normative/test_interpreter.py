"""One interpretation shares time and evidence while provider effects stay owned."""

import asyncio
import json
import unittest
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, create_autospec, patch

from provider_core.chat_errors import ChatFailed

from provider_core.conversation import (
    ConversationFailed,
    ConversationRetirementFailed,
    ToolFinished,
    ToolRejected,
    ToolReply,
)

from provider_core.interpreter import (
    EndpointFactory,
    Interpreter,
    InterpretationFailed,
    InterpretationInputRejected,
    ProseService,
)

from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.diagnostics import failure_evidence
from tests.fakes.conversation import call, interpreter_test_limits, endpoint


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "prepare",
            "parameters": {
                "type": "object",
                "properties": {"verbosity": {"type": "string", "enum": ["quiet", "full"]}},
                "required": ["verbosity"],
            },
        },
    },
    {"type": "function", "function": {"name": "inspect", "parameters": {"type": "object"}}},
    {"type": "function", "function": {"name": "report_interpretation_problem", "parameters": {"type": "object"}}},
]


def factory(model):
    def build(**grant):
        model.grant = grant

        return model

    return create_autospec(EndpointFactory, instance=True, side_effect=build)


# silent-defaults: allow-contract -- This unit helper intentionally supplies a fixed 240-second model allowance and one-megabyte context unless a test overrides either.
def interpreter(*models, timeout=240, context=1024 * 1024):
    return Interpreter(
        # repo-check: allow-tuple-generator -- Interpreter requires a fixed factory order and count for fallback and time allocation
        tuple(
            factory(model)
            for model in models
        ),
        interpretation_budget_seconds=timeout,
        reject_combined_messages_and_tools_over_bytes=context,
        **interpreter_test_limits(),
        secrets=("PRIVATE_CREDENTIAL",),
    )


def state(messages):
    return json.loads(messages[-1]["content"].split(": ", 1)[1])


def feedback(messages):
    return json.loads(next(message["content"] for message in reversed(messages) if message["role"] == "tool"))


class InterpreterTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_and_shared_factories_inherit_settings_until_the_operation_finishes(self):
        first_policy = ReportingSettings.from_config(
            {
                "logging": {"level": "INFO"},
                "diagnostics": {"operator": ["public", "external"], "job": ["public"], "model": ["public"]},
            }
        )

        later_policy = ReportingSettings.from_config(
            {
                "logging": {"level": "WARNING"},
                "diagnostics": {"operator": ["public"], "job": ["public"], "model": ["public"]},
            }
        )

        for shared_service in (False, True):
            with self.subTest(shared_service=shared_service):
                first_model = endpoint("first", call("prepare-first", "prepare", {}))
                later_model = endpoint("later", call("prepare-later", "prepare", {}))
                models = iter((first_model, later_model))

                def build(**grant):
                    model = next(models)
                    model.grant = grant

                    return model

                callback = create_autospec(EndpointFactory, instance=True, side_effect=build)
                selected_factory = ProseService(callback) if shared_service else callback

                def new_owner():
                    return Interpreter(
                        (selected_factory,),
                        interpretation_budget_seconds=30,
                        reject_combined_messages_and_tools_over_bytes=4096,
                        **interpreter_test_limits(),
                        secrets=(),
                    )

                with patch.object(ReportingSettings, "load", return_value=first_policy) as policy_source:
                    first_operation = new_owner()
                    policy_source.return_value = later_policy

                    await first_operation.run([], TOOLS, AsyncMock(return_value=ToolFinished("ready")))

                    later_operation = new_owner()

                    await later_operation.run([], TOOLS, AsyncMock(return_value=ToolFinished("ready")))

                self.assertIs(first_policy, first_model.grant["reporting"])
                self.assertIs(later_policy, later_model.grant["reporting"])

    async def test_projected_source_observation_survives_budget_envelope_and_history(self):
        from dataclasses import dataclass
        from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitivity, sensitivity, snapshot
        from provider_core.model_feedback import UploadDiagnostic, UploadFeedback
        from provider_core.payload import JsonDataclassCodec
        from provider_core.validation.upstream.nmr.v1.upload_response import UploadMember, UploadSet

        @dataclass
        class Inspection:
            diagnostic: DiagnosticSnapshot
            complete: bool

        with sensitivity(Sensitivity.INPUT, independent=True):
            expected_points = 128
            got_points = 127
            captured = snapshot(DiagnosticError(t"{expected_points=} but {got_points=}"))

        upload_ref = "upload:sha256:" + "a" * 64

        projected = UploadFeedback(
            job_ref="job:example",
            uploads=UploadSet("job:example", (UploadMember(upload_ref, "spectrum", 128, None),)),
            maximum_bytes=4096,
        ).encode(
            codec=JsonDataclassCodec(format="test.inspection.v1", value_type=Inspection),
            value=Inspection(captured, False),
            sources=(upload_ref,),
            diagnostics=(UploadDiagnostic(upload_ref, captured),),
        )

        model = endpoint(
            "fixture",
            call("inspect", "inspect", {}),
            call("history", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("finish", "prepare", {}),
        )

        requests = []
        original = model.complete

        async def complete(messages, tools, **kwargs):
            requests.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        model.complete = AsyncMock(side_effect=complete)
        owner = interpreter(model)
        result = await owner.run([], TOOLS, AsyncMock(side_effect=[ToolReply(projected), ToolFinished("ready")]))

        self.assertEqual("ready", result.value)

        for document in (
            feedback(requests[1])["value"],
            json.loads(feedback(requests[2])["value"]["records"][0]["json_text"])["value"],
        ):
            self.assertEqual(captured.occurrence, document["diagnostic"]["diagnostic_ref"])
            self.assertIn("expected_points=128", document["diagnostic"]["message"])
            self.assertFalse(document["complete"])

        await owner.retire()

    def test_invalid_deployment_budgets_fail_before_endpoint_creation(self):
        setting_names = (
            "interpretation_budget_seconds",
            "reject_combined_messages_and_tools_over_bytes",
            "end_model_visit_after_turns",
            "end_model_visit_after_rejections",
            "total_http_attempts_per_turn",
            "connection_timeout_seconds",
            "retain_history_up_to_bytes",
            "retain_history_up_to_records",
        )

        for setting_name in setting_names:
            for (rejection_case, rejected_value) in (
                ('zero', 0),
                ('long_negative', -(10**128)),
                ('unformattable_negative', -(1 << 16384)),
            ):
                with self.subTest(setting_name=setting_name, rejection_case=rejection_case):
                    endpoint_factory = Mock()

                    limits = interpreter_test_limits() | {
                        "interpretation_budget_seconds": 30,
                        "reject_combined_messages_and_tools_over_bytes": 16384,
                        setting_name: rejected_value,
                    }

                    with self.assertRaises(expected_exception=ValueError) as refusal:
                        Interpreter(
                            endpoint_factories=(endpoint_factory,),
                            secrets=(),
                            **limits,
                        )

                    endpoint_factory.assert_not_called()
                    projected = json.dumps(failure_evidence(refusal.exception, secrets=()))

                    self.assertIn(setting_name, projected)
                    self.assertIn('positive', projected)
                    self.assertNotIn('setting_value', projected)

                    if rejection_case == 'long_negative':
                        self.assertNotIn(str(rejected_value), projected)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_private_initial_context_is_rejected_before_any_model_or_science(self):
        from provider_core.diagnostics import failure_evidence

        for (messages, tools) in (
            ([{"role": "user", "content": "PRIVATE_CREDENTIAL"}], TOOLS),
            ([], [{"description": "PRIVATE_CREDENTIAL"}]),
        ):
            with self.subTest(messages=bool(messages)):
                create = AsyncMock()
                dispatch = AsyncMock()

                owner = Interpreter(
                    (create,),
                    interpretation_budget_seconds=30,
                    reject_combined_messages_and_tools_over_bytes=4096,
                    **interpreter_test_limits(),
                    secrets=("PRIVATE_CREDENTIAL",),
                )

                with self.assertRaises(InterpretationInputRejected) as caught:
                    await owner.run(messages, tools, dispatch)

                self.assertIs(owner.last_failure, caught.exception)
                self.assertTrue(owner.retirement_confirmed)
                self.assertEqual(owner.failures, ())
                create.assert_not_called()
                dispatch.assert_not_called()
                rendered = json.dumps(failure_evidence(caught.exception, secrets=()))

                self.assertIn("initial context", rendered)
                self.assertNotIn("PRIVATE_CREDENTIAL", rendered)
                self.assertNotIn("exhausted", rendered)

    async def test_time_rolls_forward_only_after_cleanup_and_windows_do_not_restart(self):
        clock = [100.0]
        deadlines = []
        first = endpoint("fast")
        second = endpoint("strong")

        async def fast(messages, tools, *, not_after):
            deadlines.append(not_after)
            clock[0] += 20

            raise ChatFailed("invalid_response", "No complete model reply.")

        async def cleanup():
            if first.retire.await_count == 1:
                clock[0] += 5

        async def strong(messages, tools, *, not_after):
            deadlines.append(not_after)

            return call("finish", "prepare", {"verbosity": "quiet"})

        (first.complete.side_effect, first.retire.side_effect) = (fast, cleanup)
        second.complete.side_effect = strong
        owner = interpreter(first, second)

        with patch("provider_core.interpreter._now", side_effect=lambda: clock[0]):
            interpretation_result = await owner.run([], TOOLS, AsyncMock(return_value=ToolFinished("ready")))

        self.assertEqual(interpretation_result.value, "ready")
        self.assertEqual(deadlines, [220, 340])
        self.assertEqual(interpretation_result.model_visit, 2)
        self.assertEqual(first.grant, {"exchange_seconds": 120, "connect_seconds": 10, "reporting": owner.reporting})
        self.assertEqual(second.grant["exchange_seconds"], 215)
        self.assertEqual(len(interpretation_result.observations), 2)
        self.assertTrue(owner.retirement_confirmed)

    async def test_retry_stays_on_same_endpoint_same_turn_after_retirement(self):
        events = []

        failure = ChatFailed(
            "http_status",
            "Unavailable.",
            response=SimpleNamespace(status=503, headers=((b"Retry-After", b"1"),))
        )

        model = endpoint("same", failure, call("finish", "prepare", {"verbosity": "full"}))
        original = model.complete

        async def complete(*args, **kwargs):
            events.append("request")

            return await original(*args, **kwargs)

        model.complete = AsyncMock(side_effect=complete)
        model.retire.side_effect = lambda: events.append("retire")
        dispatch = AsyncMock(return_value=ToolFinished("ready"))

        with patch("provider_core.interpreter.asyncio.sleep", new=AsyncMock()) as sleep:
            interpretation_result = await interpreter(model).run([], TOOLS, dispatch)

        self.assertEqual(events, ["request", "retire", "request", "retire"])
        sleep.assert_awaited_once_with(1.0)
        self.assertEqual(json.loads(interpretation_result.observations[0])["turns_started"], 1)
        self.assertEqual(model.complete.await_args_list[0].kwargs, model.complete.await_args_list[1].kwargs)
        dispatch.assert_awaited_once()
        self.assertIs(interpretation_result.failures[0][1], failure)

    async def test_shutdown_reset_does_not_erase_model_status_or_retry_after(self):
        """Use the received status even when TLS shutdown interrupts delivery."""
        from provider_core.http_response import HttpResponseHead
        from provider_core.network import NetworkIOObservation
        from provider_core.transport_errors import ExchangeFailed

        for (status, delay, attempts) in (
            (200, b"0", 1),
            (401, b"0", 1),
            (403, b"0", 1),
            (429, b"3600", 1),
            (503, b"3600", 1),
            (503, b"2", 2),
        ):
            with self.subTest(status=status, delay=delay):
                reset = ConnectionResetError("TLS peer reset")
                exchange = ExchangeFailed(
                    "Exchange failed.",
                    primary=reset,
                    response_head=HttpResponseHead(status, ((b"Retry-After", delay),)),
                    network_failure=reset,
                    network_io=NetworkIOObservation(stage="tls_shutdown", error=reset),
                )
                failure = ChatFailed("exchange_failed", "Service failure.", cause=exchange)
                refusal = ConversationFailed("No successor", cause=failure)
                advice = InterpretationFailed(((1, refusal),), ()).job_advice
                self.assertEqual(status in (200, 401, 403), "Contact the provider" in advice)
                if status == 200:
                    self.assertIn("service replied", advice)
                    self.assertNotIn("rejected", advice)
                    self.assertNotIn("Try again", advice)
                first = endpoint("first", failure, failure)
                second = endpoint("next", call("ok", "prepare", {}))
                dispatch = AsyncMock(return_value=ToolFinished("ready"))

                with patch("provider_core.interpreter.asyncio.sleep", new=AsyncMock()) as sleep:
                    await interpreter(first, second, timeout=20).run([], TOOLS, dispatch)

                self.assertEqual(attempts, first.complete.await_count)
                if attempts == 2:
                    sleep.assert_awaited_once_with(2.0)
                else:
                    sleep.assert_not_awaited()

                dispatch.assert_awaited_once()

    async def test_retry_count_and_retry_after_are_bounded_by_original_window(self):
        for (retry_after, attempts) in ((b"0", 2), (b"999", 1)):
            with self.subTest(retry_after=retry_after):
                failure = ChatFailed(
                    "http_status",
                    "Busy.",
                    response=SimpleNamespace(status=429, headers=((b"Retry-After", retry_after),)),
                )

                bad = endpoint("busy", failure, failure)
                good = endpoint("fallback", call("ok", "prepare", {}))

                with patch("provider_core.interpreter.asyncio.sleep", new=AsyncMock()):
                    await interpreter(bad, good, timeout=20).run(
                        [],
                        TOOLS,
                        AsyncMock(return_value=ToolFinished("ready"))
                    )

                self.assertEqual(bad.complete.await_count, attempts)

    async def test_permanent_error_skips_retry_and_selected_model_has_fixed_deadline(self):
        first = endpoint(
            "unauthorized",
            ChatFailed("http_status", "Unauthorized.", response=SimpleNamespace(status=401, headers=()))
        )

        second = endpoint("next", call("read", "inspect", {}), call("finish", "prepare", {}))

        interpretation_result = await interpreter(first, second).run(
            [],
            TOOLS,
            AsyncMock(side_effect=[ToolReply({"x": 1}), ToolFinished("ready")])
        )

        self.assertEqual(first.complete.await_count, 1)
        self.assertEqual(second.complete.await_args_list[0].kwargs, second.complete.await_args_list[1].kwargs)
        self.assertEqual(interpretation_result.value, "ready")

    async def test_three_proposal_rejections_escalate_with_original_request_and_retrievable_history(self):
        bad = endpoint("fast", *(call(f"bad-{i}", "prepare", {"verbosity": "invalid"}) for i in range(3)))

        good = endpoint(
            "strong",
            call("read", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("done", "prepare", {"verbosity": "quiet"}),
        )

        original = [{"role": "user", "content": "Use the original source faithfully."}]
        captures = []
        original_complete = good.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original_complete(messages, tools, **kwargs)

        good.complete = AsyncMock(side_effect=complete)

        async def dispatch(name, args, *, not_after):
            if args["verbosity"] == "invalid":
                raise ToolRejected("Use a supported verbosity; the source remains valid.")

            return ToolFinished(args)

        interpretation_result = await interpreter(bad, good).run(original, TOOLS, dispatch)

        self.assertEqual(bad.complete.await_count, 3)
        self.assertEqual(captures[0][:-1], original)
        self.assertEqual(len(state(captures[0])["history"]["records"]), 3)
        returned = feedback(captures[1])["value"]["records"][0]

        self.assertEqual(json.loads(returned["json_text"])["arguments"], {"verbosity": "invalid"})
        self.assertEqual(interpretation_result.value, {"verbosity": "quiet"})

    async def test_schema_queries_use_actual_schema_and_do_not_dispatch_science(self):
        model = endpoint(
            "fixture",
            call("query", "describe_input_constraints", {"tool": "prepare", "field": "verbosity"}),
            call("done", "prepare", {"verbosity": "quiet"}),
        )

        dispatch = AsyncMock(return_value=ToolFinished("ready"))

        await interpreter(model).run([], TOOLS, dispatch)
        field_constraints = feedback(model.complete.await_args_list[-1].args[0])["value"]

        self.assertEqual(field_constraints["schema"]["enum"], ["quiet", "full"])
        self.assertTrue(field_constraints["required"])
        dispatch.assert_awaited_once_with("prepare", {"verbosity": "quiet"}, not_after=ANY)

    async def test_dynamic_constraints_remain_provider_owned(self):
        model = endpoint(
            "fixture",
            call("query", "describe_input_constraints", {"tool": "prepare"}),
            call("done", "prepare", {})
        )

        describe = AsyncMock(return_value={"available_sources": ["source-1"]})

        await interpreter(model).run(
            [],
            TOOLS,
            AsyncMock(return_value=ToolFinished("ready")),
            describe_constraints=describe
        )

        describe.assert_awaited_once_with("prepare", None, not_after=ANY)

        self.assertEqual(
            feedback(model.complete.await_args_list[-1].args[0])["value"],
            {"available_sources": ["source-1"]}
        )

    async def test_history_reads_captured_observation_without_repeating_live_inspection(self):
        observation = {"source": "source-1", "spectrum": [1, 2]}

        model = endpoint(
            "fixture",
            call("inspect", "inspect", {"source": "source-1"}),
            call("history", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("finish", "prepare", {}),
        )

        captures = []
        original = model.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            if len(captures) == 2:
                observation["spectrum"].append(99)

            return await original(messages, tools, **kwargs)

        model.complete = AsyncMock(side_effect=complete)
        dispatch = AsyncMock(side_effect=[ToolReply(observation), ToolFinished("ready")])

        await interpreter(model).run([], TOOLS, dispatch)
        record = feedback(captures[2])["value"]["records"][0]

        self.assertEqual(json.loads(record["json_text"])["value"]["spectrum"], [1, 2])
        self.assertIn("historical", record["validity"])
        self.assertEqual(dispatch.await_count, 2)

    async def test_uncertain_retirement_prevents_retry_and_escalation(self):
        first = endpoint("bad", ChatFailed("http_status", "Busy.", response=SimpleNamespace(status=503, headers=())))
        first.retirement_confirmed = False
        next_model = endpoint("unused")

        with self.assertRaises(ConversationRetirementFailed):
            await interpreter(first, next_model).run([], TOOLS, AsyncMock())

        self.assertEqual(first.complete.await_count, 1)
        next_model.complete.assert_not_awaited()

    async def test_scientific_failure_never_escalates_even_if_its_type_is_conversation_failed(self):
        for failure in (RuntimeError("Scientific failure."), ConversationFailed("Scientific operation stopped.")):
            with self.subTest(failure=type(failure).__name__):
                first = endpoint("first", call("prepare", "prepare", {}))
                second = endpoint("unused")
                owner = interpreter(first, second)

                with self.assertRaises(type(failure)) as caught:
                    await owner.run([], TOOLS, AsyncMock(side_effect=failure))

                self.assertIs(caught.exception, failure)
                second.complete.assert_not_awaited()
                first.retire.assert_not_awaited()
                await owner.retire()
                first.retire.assert_awaited()

    async def test_cancellation_identity_survives_cleanup_failure(self):
        cancellation = asyncio.CancelledError()
        first = endpoint("first", call("prepare", "prepare", {}))
        first.retire.side_effect = OSError("Cleanup failed.")

        with self.assertRaises(asyncio.CancelledError) as caught:
            await interpreter(first).run([], TOOLS, AsyncMock(side_effect=cancellation))

        self.assertIs(caught.exception, cancellation)
        self.assertIsInstance(cancellation.__cause__, ConversationRetirementFailed)
        self.assertIs(cancellation.__cause__.cause, cancellation)

    async def test_expired_job_deadline_never_creates_an_endpoint(self):
        build = AsyncMock()

        owner = Interpreter(
            (build,),
            interpretation_budget_seconds=240,
            reject_combined_messages_and_tools_over_bytes=8192,
            **interpreter_test_limits(),
            secrets=(),
        )

        with self.assertRaises(InterpretationFailed):
            await owner.run([], TOOLS, AsyncMock(), not_after=asyncio.get_running_loop().time() - 1)

        build.assert_not_called()

    async def test_total_turn_limit_bounds_inspections_without_using_rejection_budget(self):
        model = endpoint("fixture", *(call(f"inspect-{i}", "inspect", {}) for i in range(12)))
        dispatch = AsyncMock(return_value=ToolReply({"valid": True}))

        with self.assertRaises(InterpretationFailed):
            await interpreter(model).run([], TOOLS, dispatch)

        self.assertEqual(dispatch.await_count, 12)
        self.assertEqual(state(model.complete.await_args_list[-1].args[0])["budget"]["rejections_remaining"], 3)

    async def test_configured_turn_limit_and_connection_timeout_reach_the_model(self):
        model = endpoint("fixture", *(call(f"inspect-{index}", "inspect", {}) for index in range(3)))
        limits = interpreter_test_limits() | {"end_model_visit_after_turns": 2, "connection_timeout_seconds": 4}

        owner = Interpreter(
            endpoint_factories=(factory(model),),
            interpretation_budget_seconds=30,
            reject_combined_messages_and_tools_over_bytes=16384,
            secrets=(),
            **limits,
        )

        dispatch = AsyncMock(return_value=ToolReply({"valid": True}))

        with self.assertRaises(expected_exception=InterpretationFailed):
            await owner.run(messages=[], tools=TOOLS, dispatch=dispatch)

        self.assertEqual(first=2, second=model.complete.await_count)
        self.assertEqual(first=4, second=model.grant["connect_seconds"])
        self.assertEqual(first=0, second=state(model.complete.await_args_list[-1].args[0])["budget"]["turns_remaining"])

    async def test_configured_correction_limit_stops_after_rejection(self):
        model = endpoint("fixture", call("one", "inspect", {}), call("two", "inspect", {}))
        limits = interpreter_test_limits() | {"end_model_visit_after_rejections": 1}

        owner = Interpreter(
            endpoint_factories=(factory(model),),
            interpretation_budget_seconds=30,
            reject_combined_messages_and_tools_over_bytes=16384,
            secrets=(),
            **limits,
        )

        with self.assertRaises(expected_exception=InterpretationFailed):
            await owner.run(
                messages=[],
                tools=TOOLS,
                dispatch=AsyncMock(side_effect=ToolRejected("Correct the proposal"))
            )

        self.assertEqual(first=1, second=model.complete.await_count)

    async def test_configured_http_attempt_limit_stops_retry(self):
        failure = ChatFailed("http_status", "Unavailable", response=SimpleNamespace(status=503, headers=()))
        model = endpoint("fixture", failure, call("later", "prepare", {"verbosity": "full"}))
        limits = interpreter_test_limits() | {"total_http_attempts_per_turn": 1}

        owner = Interpreter(
            endpoint_factories=(factory(model),),
            interpretation_budget_seconds=30,
            reject_combined_messages_and_tools_over_bytes=16384,
            secrets=(),
            **limits,
        )

        with self.assertRaises(expected_exception=InterpretationFailed):
            await owner.run(messages=[], tools=TOOLS, dispatch=AsyncMock())

        self.assertEqual(first=1, second=model.complete.await_count)

    async def test_configured_history_limits_evict_older_evidence(self):
        for (max_bytes, max_records, first_text) in ((80, 48, "x" * 100), (1024, 1, "small")):
            with self.subTest(max_bytes=max_bytes, max_records=max_records):
                first = endpoint(
                    "first",
                    call("one", "inspect", {}),
                    call("two", "inspect", {}),
                    ChatFailed("invalid_response", "No usable reply"),
                )

                second = endpoint("second", call("finish", "prepare", {"verbosity": "full"}))

                limits = interpreter_test_limits() | {
                    "retain_history_up_to_bytes": max_bytes,
                    "retain_history_up_to_records": max_records,
                }

                owner = Interpreter(
                    endpoint_factories=(factory(first), factory(second)),
                    interpretation_budget_seconds=30,
                    reject_combined_messages_and_tools_over_bytes=16384,
                    secrets=(),
                    **limits,
                )

                dispatch = AsyncMock(
                    side_effect=[ToolReply({"text": first_text}), ToolReply({"text": "ok"}), ToolFinished("ready")]
                )

                await owner.run(messages=[], tools=TOOLS, dispatch=dispatch)
                catalogue = state(second.complete.await_args.args[0])["history"]

                self.assertEqual(first=1, second=catalogue["unavailable_records"])
                self.assertEqual(first=["record-2"], second=[record["ref"] for record in catalogue["records"]])

    async def test_context_overflow_stops_before_network_or_scientific_dispatch(self):
        model = endpoint("unused")
        dispatch = AsyncMock()

        with self.assertRaises(InterpretationFailed):
            await interpreter(model, context=100).run([], TOOLS, dispatch)

        model.complete.assert_not_awaited()
        dispatch.assert_not_awaited()

    async def test_large_history_read_is_explicitly_partial_and_whole_next_context_still_fits(self):
        first = endpoint("fast", call("inspect", "inspect", {}), ChatFailed("invalid_response", "No usable reply."))

        second = endpoint(
            "strong",
            call("read", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("done", "prepare", {}),
        )

        dispatch = AsyncMock(side_effect=[ToolReply({"text": "x" * 80000}), ToolFinished("ready")])
        captures = []
        original = second.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        second.complete = AsyncMock(side_effect=complete)
        interpretation_result = await interpreter(first, second, context=32768).run([], TOOLS, dispatch)

        self.assertEqual(interpretation_result.correction_failures, ())
        history_fragment = feedback(captures[1])["value"]["records"][0]

        self.assertFalse(history_fragment["complete"])
        self.assertEqual(history_fragment["next_cursor"], len(history_fragment["json_text"]))
        self.assertLess(history_fragment["next_cursor"], history_fragment["bytes"])
        self.assertEqual(dispatch.await_count, 2)

    async def test_history_evictions_and_missing_references_are_explicit(self):
        first = endpoint(
            "fast",
            call("one", "inspect", {}),
            call("two", "inspect", {}),
            ChatFailed("invalid_response", "No usable reply."),
        )

        second = endpoint(
            "strong",
            call("read", "read_interpretation_records", {"records": [{"ref": "record-1"}, {"ref": "record-2"}]}),
            call("done", "prepare", {}),
        )

        dispatch = AsyncMock(
            side_effect=[ToolReply({"text": "x" * 600000}), ToolReply({"text": "y" * 600000}), ToolFinished("ready")]
        )

        captures = []
        original = second.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        second.complete = AsyncMock(side_effect=complete)

        await interpreter(first, second, context=3 * 1024 * 1024).run([], TOOLS, dispatch)
        catalogue = state(captures[0])["history"]

        self.assertEqual(catalogue["unavailable_records"], 1)
        self.assertEqual([record["ref"] for record in catalogue["records"]], ["record-2"])
        history_records = feedback(captures[1])["value"]["records"]

        self.assertEqual(history_records[0], {"ref": "record-1", "status": "unavailable"})
        self.assertTrue(history_records[1]["complete"])

    async def test_decoded_credential_in_history_is_never_forwarded_or_retrieved(self):
        model = endpoint("fixture", call("inspect", "inspect", {}))

        with self.assertRaises(InterpretationFailed):
            await interpreter(model).run([], TOOLS, AsyncMock(return_value=ToolReply({"text": "PRIVATE_CREDENTIAL"})))

        self.assertEqual(model.complete.await_count, 1)

    async def test_protocol_corrections_share_the_advertised_rejection_budget(self):
        bad = call("bad", "prepare", {})
        bad["tool_calls"][0]["function"]["arguments"] = "not JSON"
        model = endpoint("fixture", bad, call("done", "prepare", {}))
        captures = []
        original = model.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        model.complete = AsyncMock(side_effect=complete)

        await interpreter(model).run([], TOOLS, AsyncMock(return_value=ToolFinished("ready")))
        self.assertEqual(state(captures[1])["budget"]["rejections_remaining"], 2)

    async def test_retire_during_a_model_visit_cannot_open_a_successor(self):
        (entered, released) = (asyncio.Event(), asyncio.Event())
        (first, second) = (endpoint("active"), endpoint("unused"))

        async def complete(*args, **kwargs):
            entered.set()
            await released.wait()

            return call("late", "prepare", {})

        first.complete.side_effect = complete
        first.retire.side_effect = released.set
        dispatch = AsyncMock()
        owner = interpreter(first, second)
        running = asyncio.create_task(owner.run([], TOOLS, dispatch))

        await entered.wait()
        await owner.retire()

        with self.assertRaises(ConversationFailed):
            await running

        self.assertFalse(hasattr(second, "grant"))
        dispatch.assert_not_awaited()

    async def test_late_model_reply_cannot_start_preparation_after_allocation(self):
        clock = [100.0]
        (first, second) = (endpoint("late"), endpoint("next", call("ok", "prepare", {})))

        async def complete(*args, not_after, **kwargs):
            clock[0] = not_after + 1

            return call("too-late", "prepare", {})

        first.complete.side_effect = complete
        dispatch = AsyncMock(return_value=ToolFinished("ready"))

        with patch("provider_core.interpreter._now", side_effect=lambda: clock[0]):
            await interpreter(first, second).run([], TOOLS, dispatch)

        dispatch.assert_awaited_once_with("prepare", {}, not_after=ANY)
        self.assertEqual(first.complete.await_count, 1)
        self.assertEqual(second.complete.await_count, 1)

    async def test_retire_during_retry_backoff_cannot_resend_after_confirmed_retirement(self):
        (sleeping, released) = (asyncio.Event(), asyncio.Event())
        failure = ChatFailed("http_status", "Busy.", response=SimpleNamespace(status=503, headers=()))
        (first, second) = (endpoint("busy", failure, call("late", "prepare", {})), endpoint("unused"))

        async def backoff(seconds):
            sleeping.set()
            await released.wait()

        owner = interpreter(first, second)

        with patch("provider_core.interpreter.asyncio.sleep", side_effect=backoff):
            running = asyncio.create_task(owner.run([], TOOLS, AsyncMock()))

            await sleeping.wait()
            await owner.retire()
            self.assertTrue(owner.retirement_confirmed)
            released.set()

            with self.assertRaises(ConversationFailed):
                await running

        self.assertEqual(first.complete.await_count, 1)
        self.assertFalse(hasattr(second, "grant"))

    async def test_accepted_preparation_is_not_replayed_if_it_finishes_after_model_window(self):
        clock = [100.0]
        (first, second) = (endpoint("first", call("prepare", "prepare", {})), endpoint("unused"))

        async def dispatch(name, arguments, *, not_after):
            clock[0] += 200

            return ToolFinished("prepared")

        with patch("provider_core.interpreter._now", side_effect=lambda: clock[0]):
            interpretation_result = await interpreter(first, second).run([], TOOLS, dispatch)

        self.assertEqual(interpretation_result.value, "prepared")
        self.assertFalse(hasattr(second, "grant"))

    async def test_prior_model_failure_remains_attached_to_later_scientific_failure(self):
        earlier = ChatFailed("invalid_response", "Incomplete reply.")
        first = endpoint("first", earlier)
        second = endpoint("second", call("prepare", "prepare", {}))
        scientific = RuntimeError("Scientific operation failed.")
        owner = interpreter(first, second)
        observed_before_effects = []

        async def dispatch(name, arguments, *, not_after):
            observed_before_effects.extend(owner.failures)
            raise scientific

        with self.assertRaises(RuntimeError) as caught:
            await owner.run([], TOOLS, dispatch)

        self.assertIs(caught.exception, scientific)
        self.assertTrue(any((cause is earlier) for (_, cause) in observed_before_effects))
        await owner.retire()
        self.assertTrue(any((cause is earlier) for (_, cause) in owner.failures))
        context = scientific.__cause__

        self.assertIsInstance(context, ConversationFailed)
        self.assertTrue(any((cause is earlier) for (_, cause) in context.endpoint_failures))

    async def test_exhaustion_exposes_original_failures_to_existing_protected_projection(self):
        from provider_core.failure_projection import owned_details, owned_relationships

        model = endpoint("first", ChatFailed("invalid_response", "Incomplete reply."))

        with self.assertRaises(InterpretationFailed) as caught:
            await interpreter(model).run([], TOOLS, AsyncMock())

        self.assertIn("message", owned_details(caught.exception))
        relationships = tuple(owned_relationships(caught.exception))

        self.assertTrue(any(isinstance(cause, ChatFailed) for (_, cause) in relationships))

    async def test_provider_crash_propagates_before_blocked_cleanup_with_exact_owner_retained(self):
        (entered, release) = (asyncio.Event(), asyncio.Event())
        first = endpoint("first", call("prepare", "prepare", {}))

        async def blocked_cleanup():
            entered.set()
            await release.wait()

        first.retire.side_effect = blocked_cleanup
        crash = RuntimeError("Provider-established native crash.")
        owner = interpreter(first)

        async with asyncio.timeout(1):
            with self.assertRaises(RuntimeError) as caught:
                await owner.run([], TOOLS, AsyncMock(side_effect=crash))

        self.assertIs(caught.exception, crash)
        self.assertFalse(entered.is_set())
        cleanup = asyncio.create_task(owner.retire())

        await entered.wait()
        self.assertFalse(cleanup.done())
        release.set()
        await cleanup

    async def test_protected_protocol_correction_causes_survive_success_and_retirement(self):
        malformed = call("malformed", "prepare", {})
        malformed["tool_calls"][0]["function"]["arguments"] = "not JSON"
        model = endpoint("fixture", malformed, call("done", "prepare", {}))
        owner = interpreter(model)
        interpretation_result = await owner.run([], TOOLS, AsyncMock(return_value=ToolFinished("ready")))

        self.assertEqual(len(interpretation_result.correction_failures), 1)
        (visit, turn, failure) = interpretation_result.correction_failures[0]

        self.assertEqual((visit, turn), (1, 1))
        from nmr_diagnostics import DiagnosticSnapshot

        self.assertIsInstance(failure, DiagnosticSnapshot)
        self.assertIsNotNone(failure.cause)
        await owner.retire()
        self.assertEqual(owner.correction_failures, interpretation_result.correction_failures)

    async def test_unverified_model_input_problem_advances_without_finishing_or_invalidating_job(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        first = endpoint(
            "first",
            call("claim", "report_interpretation_problem", {"detail": "Cannot encode this source."})
        )

        second = endpoint("second", call("prepare", "prepare", {}))

        async def dispatch(name, arguments, *, not_after):
            if name == "report_interpretation_problem":
                raise ModelReportedInterpretationProblem(
                    model_summary="The model could not interpret the source; invalidity is not established."
                )

            return ToolFinished("prepared")

        interpretation_result = await interpreter(first, second).run([], TOOLS, dispatch)

        self.assertEqual(interpretation_result.value, "prepared")
        self.assertEqual(first.complete.await_count, 1)
        self.assertEqual(second.complete.await_count, 1)
        self.assertEqual(interpretation_result.correction_failures, ())
        catalogue = state(second.complete.await_args.args[0])["history"]

        self.assertEqual(catalogue["records"][0]["kind"], "unverified_interpretation_problem")
        first.retire.assert_awaited()

    async def test_endpoint_construction_time_consumes_its_existing_model_window(self):
        clock = [100.0]
        model = endpoint("fixture", call("done", "prepare", {}))

        def build(**grant):
            clock[0] += 20

            return model

        owner = Interpreter(
            (build,),
            interpretation_budget_seconds=240,
            reject_combined_messages_and_tools_over_bytes=16384,
            **interpreter_test_limits(),
            secrets=(),
        )

        with patch("provider_core.interpreter._now", side_effect=lambda: clock[0]):
            interpretation_result = await owner.run(
                [],
                TOOLS,
                AsyncMock(return_value=ToolFinished("ready")),
                not_after=135,
            )

        self.assertEqual(interpretation_result.value, "ready")
        self.assertEqual(model.complete.await_args.kwargs["not_after"], 135)

        self.assertEqual(
            state(model.complete.await_args.args[0])["budget"]["model_seconds_remaining"],
            15,
        )

    async def test_history_cursor_resumes_the_same_captured_json_without_reinspection(self):
        model = endpoint(
            "fixture",
            call("inspect", "inspect", {}),
            call("full", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("tail", "read_interpretation_records", {"records": [{"ref": "record-1", "cursor": 17}]}),
            call("done", "prepare", {}),
        )

        captures = []
        original = model.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        model.complete = AsyncMock(side_effect=complete)
        observation = {"text": 'Quoted "spectrum" and Unicode: λ'}
        dispatch = AsyncMock(side_effect=[ToolReply(observation), ToolFinished("ready")])

        await interpreter(model).run([], TOOLS, dispatch)
        full = feedback(captures[2])["value"]["records"][0]
        tail = feedback(captures[3])["value"]["records"][0]

        self.assertEqual(tail["cursor"], 17)
        self.assertTrue(tail["complete"])
        self.assertNotIn("next_cursor", tail)
        self.assertEqual(full["json_text"][:17] + tail["json_text"], full["json_text"])
        self.assertEqual(json.loads(full["json_text"])["value"], observation)
        self.assertEqual(dispatch.await_count, 2)

    async def test_provider_argument_normalization_does_not_rewrite_captured_history(self):
        model = endpoint(
            "fixture",
            call("inspect", "inspect", {"source": "source-1", "selection": [1, 2]}),
            call("history", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("done", "prepare", {}),
        )

        captures = []
        original = model.complete

        async def complete(messages, tools, **kwargs):
            captures.append(deepcopy(messages))

            return await original(messages, tools, **kwargs)

        async def dispatch(name, arguments, *, not_after):
            if name == "inspect":
                arguments.pop("source")
                arguments["selection"].append(3)

                return ToolReply({"rows": 2})

            return ToolFinished("ready")

        model.complete = AsyncMock(side_effect=complete)

        await interpreter(model).run([], TOOLS, dispatch)
        record = feedback(captures[2])["value"]["records"][0]

        self.assertEqual(
            json.loads(record["json_text"])["arguments"],
            {"source": "source-1", "selection": [1, 2]},
        )

    async def test_history_pagination_budgets_escaped_payload_and_current_assistant_message(self):
        for text in ('"\\' * 40000, "λ" * 40000):
            with self.subTest(escape=text[0]):
                first = endpoint("first", call("inspect", "inspect", {}))
                read = call("read", "read_interpretation_records", {"records": [{"ref": "record-1"}]})
                read["reasoning_content"] = "model reasoning " * 700
                second = endpoint("second", read, call("done", "prepare", {}))
                dispatch = AsyncMock(side_effect=[ToolReply({"text": text}), ToolFinished("ready")])
                interpretation_result = await interpreter(first, second, context=32768).run([], TOOLS, dispatch)

                self.assertEqual(interpretation_result.value, "ready")
                self.assertEqual(second.complete.await_count, 2)
                (final_messages, final_tools) = second.complete.await_args.args

                size = len(
                    json
                    .dumps(
                        {"messages": final_messages, "tools": final_tools},
                        ensure_ascii=True,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    .encode("ascii"),
                )

                self.assertLessEqual(size, 32768)
                self.assertEqual(dispatch.await_count, 2)

    async def test_provider_constraint_reader_failure_propagates_without_model_fallback(self):
        first = endpoint("first", call("query", "describe_input_constraints", {"tool": "prepare"}))
        second = endpoint("unused", call("unexpected", "prepare", {}))
        failure = ConversationFailed("Provider constraints are unavailable.")
        owner = interpreter(first, second)

        with self.assertRaises(ConversationFailed) as caught:
            await owner.run(
                [],
                TOOLS,
                AsyncMock(return_value=ToolFinished("unexpected fallback")),
                describe_constraints=AsyncMock(side_effect=failure),
            )

        self.assertIs(caught.exception, failure)
        self.assertFalse(hasattr(second, "grant"))
        await owner.retire()

    async def test_unknown_path_below_boolean_schema_gets_correction_instead_of_provider_failure(self):
        tools = [
            {
                "type": "function",
                "function": {"name": "prepare", "parameters": {"type": "object", "properties": {"opaque": True}}},
            }
        ]

        model = endpoint(
            "fixture",
            call("query", "describe_input_constraints", {"tool": "prepare", "field": "opaque.anything"}),
            call("done", "prepare", {}),
        )

        interpretation_result = await interpreter(model).run([], tools, AsyncMock(return_value=ToolFinished("ready")))

        self.assertEqual(interpretation_result.value, "ready")
        self.assertEqual(len(interpretation_result.correction_failures), 1)
        from nmr_diagnostics import DiagnosticSnapshot

        self.assertIsInstance(interpretation_result.correction_failures[0][2], DiagnosticSnapshot)

    async def test_accepted_preparation_remains_owned_when_model_retirement_fails(self):
        prepared = object()
        model = endpoint("fixture", call("prepare", "prepare", {}))
        model.retire.side_effect = OSError("Model cleanup failed.")
        owner = interpreter(model)
        dispatch = AsyncMock(return_value=ToolFinished(prepared))

        with self.assertRaises(ConversationRetirementFailed):
            await owner.run([], TOOLS, dispatch)

        self.assertIs(owner.accepted_result.value, prepared)
        self.assertIsInstance(owner.last_failure, ConversationRetirementFailed)
        model.retire.side_effect = None

        await owner.retire()
        self.assertIs(owner.accepted_result.value, prepared)
        dispatch.assert_awaited_once()

    async def test_partial_history_page_reserves_status_for_later_batch_records(self):
        first = endpoint(
            "first",
            call("small", "inspect", {"source": "small"}),
            call("large", "inspect", {"source": "large"}),
        )

        second = endpoint(
            "second",
            call(
                "batch",
                "read_interpretation_records",
                {
                    "records": [{"ref": "record-2"}, {"ref": "record-1"}],
                },
            ),
            call("done", "prepare", {}),
        )

        dispatch = AsyncMock(
            side_effect=[
                ToolReply({"rows": 2}),
                ToolReply({"text": "x" * 80000}),
                ToolFinished("ready"),
            ]
        )

        interpretation_result = await interpreter(first, second, context=32768).run([], TOOLS, dispatch)

        self.assertEqual(interpretation_result.correction_failures, ())
        records = feedback(second.complete.await_args.args[0])["value"]["records"]

        self.assertEqual([record["ref"] for record in records], ["record-2", "record-1"])
        self.assertFalse(records[0]["complete"])
        self.assertIn(records[1]["status"], {"returned", "deferred"})
        self.assertEqual(dispatch.await_count, 3)

    async def test_unlisted_tool_is_repaired_before_any_provider_code_runs(self):
        model = endpoint(
            "fixture",
            call("unknown", "unlisted_operation", {}),
            call("accepted", "prepare", {"verbosity": "quiet"}),
        )

        dispatch = AsyncMock(return_value=ToolFinished("ready"))
        interpretation_result = await interpreter(model).run([], TOOLS, dispatch)

        dispatch.assert_awaited_once_with("prepare", {"verbosity": "quiet"}, not_after=ANY)
        self.assertEqual(interpretation_result.value, "ready")
        self.assertEqual(len(interpretation_result.correction_failures), 1)

    async def test_stable_instructions_precede_changing_turn_context(self):
        messages = [
            {"role": "system", "content": "Provider instructions: preserve original scientific input."},
            {"role": "user", "content": "Original source text."},
        ]

        model = endpoint(
            "fixture",
            call("inspect", "inspect", {}),
            call("done", "prepare", {}),
        )

        captures = []
        original = model.complete

        async def complete(current_messages, tools, **kwargs):
            captures.append(deepcopy(current_messages))

            return await original(current_messages, tools, **kwargs)

        model.complete = AsyncMock(side_effect=complete)

        await interpreter(model).run(
            messages,
            TOOLS,
            AsyncMock(side_effect=[ToolReply({"rows": 2}), ToolFinished("ready")]),
        )

        self.assertEqual(captures[0][: len(messages)], messages)
        self.assertEqual(captures[1][: len(messages)], messages)
        self.assertEqual(captures[0][-1]["role"], "user")
        self.assertEqual(captures[1][-1]["role"], "user")
        self.assertEqual(state(captures[0])["budget"]["turns_remaining"], 11)
        self.assertEqual(state(captures[1])["budget"]["turns_remaining"], 10)

    async def test_handoff_is_not_accepted_preparation_and_waits_for_retirement(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        (entered, release) = (asyncio.Event(), asyncio.Event())
        report = ModelReportedInterpretationProblem(model_summary="This model could not interpret the source.")
        first = endpoint("first", call("report", "report_interpretation_problem", {}))
        second = endpoint("second", call("prepare", "prepare", {}))

        async def retire():
            entered.set()
            await release.wait()

        first.retire.side_effect = retire
        dispatch = AsyncMock(side_effect=[report, ToolFinished("ready")])
        owner = interpreter(first, second)
        running = asyncio.create_task(owner.run([], TOOLS, dispatch))

        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertIsNone(owner.accepted_result)
            self.assertFalse(hasattr(second, "grant"))
        finally:
            release.set()
            interpretation_result = await running

        self.assertEqual(interpretation_result.value, "ready")
        self.assertEqual(interpretation_result.failures, ((1, report),))
        self.assertEqual(interpretation_result.correction_failures, ())
        self.assertNotIn("failure", json.loads(interpretation_result.observations[0])["routes"][0])

    async def test_unverified_reports_remain_claims_when_the_model_ladder_is_exhausted(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        reports = [
            ModelReportedInterpretationProblem(model_summary="First model declined."),
            ModelReportedInterpretationProblem(model_summary="Second model declined."),
        ]

        first = endpoint("first", call("first-report", "report_interpretation_problem", {}))
        second = endpoint("second", call("second-report", "report_interpretation_problem", {}))
        owner = interpreter(first, second)

        with self.assertRaises(InterpretationFailed) as caught:
            await owner.run([], TOOLS, AsyncMock(side_effect=reports))

        self.assertEqual(caught.exception.failures, ((1, reports[0]), (2, reports[1])))
        self.assertIsNone(owner.accepted_result)
        self.assertEqual(caught.exception.correction_failures, ())
        self.assertTrue(owner.retirement_confirmed)

    async def test_report_claim_is_available_on_demand_without_promoting_private_causes(self) -> None:
        from provider_core.interpreter import ModelReportedInterpretationProblem

        admitted_claim = "ADMITTED_REPORT_CANARY: the inspected source evidence conflicts."
        private_cause = "PRIVATE_CAUSE_CANARY"
        private_argument = "PRIVATE_ARGUMENT_CANARY"
        report = ModelReportedInterpretationProblem(model_summary=admitted_claim)
        report.__cause__ = RuntimeError(private_cause)
        first = endpoint("first", call("report", "report_interpretation_problem", {"detail": private_argument}))

        second = endpoint(
            "second",
            call("read", "read_interpretation_records", {"records": [{"ref": "record-1"}]}),
            call("finish", "prepare", {}),
        )

        owner = interpreter(first, second)

        interpretation_result = await owner.run([], TOOLS, AsyncMock(side_effect=[report, ToolFinished("ready")]))

        self.assertEqual("ready", interpretation_result.value)
        first.retire.assert_awaited_once()
        second.retire.assert_awaited_once()
        initial_messages = second.complete.await_args_list[0].args[0]
        catalogue = state(initial_messages)["history"]["records"]

        self.assertEqual(1, len(catalogue))
        self.assertEqual("unverified_interpretation_problem", catalogue[0]["kind"])
        self.assertNotIn(admitted_claim, json.dumps(initial_messages))
        returned_record = feedback(second.complete.await_args_list[1].args[0])["value"]["records"][0]

        self.assertEqual("returned", returned_record["status"])
        self.assertIs(True, returned_record["complete"])
        self.assertEqual({"claim": admitted_claim}, json.loads(returned_record["json_text"]))

        for completion_call in second.complete.await_args_list:
            self.assertNotIn(private_cause, json.dumps(completion_call.args))
            self.assertNotIn(private_argument, json.dumps(completion_call.args))

    async def _report_history(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        for final_report in (False, True):
            with self.subTest(exhaustion=final_report):
                private = "PRIVATE_REPORT_CANARY"
                original = RuntimeError(private)
                report = ModelReportedInterpretationProblem(model_summary="This model could not choose an input.")

                first = endpoint(
                    "first",
                    call("malformed", "report_interpretation_problem", {"message": private, "extra": True}),
                    call("report", "report_interpretation_problem", {"message": private}),
                )

                last_tool = "prepare"

                if final_report:
                    last_tool = "report_interpretation_problem"

                second = endpoint(
                    "second",
                    call(
                        "history",
                        "read_interpretation_records",
                        {
                            "records": [{"ref": "record-1"}, {"ref": "record-2"}],
                        },
                    ),
                    call("final", last_tool, {}),
                )

                async def dispatch(name, arguments, *, not_after):
                    if "extra" in arguments:
                        raise ToolRejected("Use only the report fields supplied in the schema.")

                    if name == "report_interpretation_problem":
                        raise report from original

                    return ToolFinished(None)

                owner = interpreter(first, second)

                if final_report:
                    with self.assertRaises(InterpretationFailed) as caught:
                        await owner.run([], TOOLS, dispatch)

                    failures = caught.exception.failures

                    self.assertIsNone(owner.accepted_result)
                else:
                    interpretation_result = await owner.run([], TOOLS, dispatch)

                    self.assertIsNone(interpretation_result.value)
                    self.assertIsNotNone(owner.accepted_result)
                    failures = interpretation_result.failures

                await owner.retire()
                records = feedback(second.complete.await_args.args[0])["value"]["records"]

                yield (failures, report, original, records, second, private)

    async def test_report_history_retains_protected_cause_and_model_summary(self):
        from provider_core.failure_projection import owned_details

        async for (failures, report, original, records, _second, _private) in self._report_history():
            self.assertIs(failures[0][1], report)
            self.assertIs(report.__cause__, original)
            self.assertEqual({}, owned_details(report))
            self.assertEqual(json.loads(records[1]["json_text"])["claim"], report.model_summary)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    async def test_report_history_excludes_private_arguments(self):
        async for (_failures, _report, _original, records, second, private) in self._report_history():
            for completion_call in second.complete.await_args_list:
                self.assertNotIn(private, json.dumps(completion_call.args))

            for record in records:
                self.assertNotIn("arguments", json.loads(record["json_text"]))

    async def test_settled_inspection_expiry_advances_only_after_provider_and_model_cleanup(self):
        from provider_core.interpreter import ModelWindowExpired

        for through_constraints in (False, True):
            with self.subTest(constraints=through_constraints):
                (entered, settled) = (asyncio.Event(), asyncio.Event())
                events = []
                action = ("inspect", {})

                if through_constraints:
                    action = ("describe_input_constraints", {"tool": "prepare"})

                first = endpoint("first", call("inspect", *action))
                second = endpoint("second", call("done", "prepare", {}))
                expired = ModelWindowExpired()

                async def inspect(*args, not_after):
                    self.assertEqual(not_after, first.complete.await_args.kwargs["not_after"])
                    entered.set()
                    await settled.wait()
                    events.append("provider settled")
                    raise expired

                async def dispatch(name, arguments, *, not_after):
                    if name == "inspect":
                        return await inspect(not_after=not_after)

                    events.append("prepare")

                    return ToolFinished(None)

                first.retire.side_effect = lambda: events.append("model retired")
                owner = interpreter(first, second)
                constraint_reader = None

                if through_constraints:
                    constraint_reader = inspect

                running = asyncio.create_task(
                    owner.run(
                        [],
                        TOOLS,
                        dispatch,
                        describe_constraints=constraint_reader,
                    )
                )

                await asyncio.wait_for(entered.wait(), 2)

                try:
                    self.assertFalse(hasattr(second, "grant"))
                    first.retire.assert_not_awaited()
                finally:
                    settled.set()

                interpretation_result = await running

                self.assertIsNone(interpretation_result.value)
                self.assertEqual(events, ["provider settled", "model retired", "prepare"])
                self.assertIs(interpretation_result.failures[0][1].__cause__, expired)

    async def test_independent_inspection_timeout_is_not_a_model_window_signal(self):
        first = endpoint("first", call("inspect", "inspect", {}))
        second = endpoint("unused", call("unexpected", "prepare", {}))
        failure = TimeoutError("Scientific reader did not settle.")
        owner = interpreter(first, second)

        with self.assertRaises(TimeoutError) as caught:
            await owner.run([], TOOLS, AsyncMock(side_effect=failure))

        self.assertIs(caught.exception, failure)
        self.assertFalse(hasattr(second, "grant"))
        first.retire.assert_not_awaited()
        await owner.retire()

    async def test_deadline_grant_does_not_cancel_late_none_valued_acceptance(self):
        clock = [100.0]
        first = endpoint("first", call("prepare", "prepare", {}))
        second = endpoint("unused")
        first.retire.side_effect = OSError("Model retirement failed.")
        prepared = []

        async def dispatch(name, arguments, *, not_after):
            self.assertEqual(not_after, 220)
            prepared.append(object())
            clock[0] = 230

            return ToolFinished(None)

        owner = interpreter(first, second)

        with patch("provider_core.interpreter._now", side_effect=lambda: clock[0]):
            with self.assertRaises(ConversationRetirementFailed):
                await owner.run([], TOOLS, dispatch)

        self.assertIsNotNone(owner.accepted_result)
        self.assertIsNone(owner.accepted_result.value)
        self.assertEqual(len(prepared), 1)
        self.assertFalse(hasattr(second, "grant"))
        first.retire.side_effect = None

        await owner.retire()

    async def test_retirement_during_admitted_preparation_retains_late_acceptance(self):
        (entered, finish) = (asyncio.Event(), asyncio.Event())
        first = endpoint("first", call("prepare", "prepare", {}))
        unused = endpoint("unused")

        async def held_preparation(name, arguments, *, not_after):
            entered.set()
            await finish.wait()

            return ToolFinished(None)

        dispatch = AsyncMock(side_effect=held_preparation)
        owner = interpreter(first, unused)
        running = asyncio.create_task(owner.run([], TOOLS, dispatch))

        try:
            await entered.wait()
            await owner.retire()
            self.assertFalse(running.done())
            finish.set()
            interpretation_result = await running

            self.assertIsNone(interpretation_result.value)
            self.assertIsNotNone(owner.accepted_result)
            self.assertEqual(owner.accepted_result.model_visit, 1)
            dispatch.assert_awaited_once()
            self.assertFalse(hasattr(unused, "grant"))
        finally:
            finish.set()
            await asyncio.gather(running, return_exceptions=True)
            await owner.retire()

    async def test_dynamic_constraint_reader_can_defer_to_schema_without_duplicating_it(self):
        for metadata in (NotImplemented, None):
            with self.subTest(schema_fallback=(metadata is NotImplemented)):
                model = endpoint(
                    "fixture",
                    call("constraints", "describe_input_constraints", {"tool": "prepare", "field": "verbosity"}),
                    call("done", "prepare", {}),
                )

                reader = AsyncMock(return_value=metadata)

                await interpreter(model).run(
                    [],
                    TOOLS,
                    AsyncMock(return_value=ToolFinished(None)),
                    describe_constraints=reader,
                )

                constraint_description = feedback(model.complete.await_args.args[0])["value"]

                if metadata is NotImplemented:
                    self.assertEqual(constraint_description["schema"]["enum"], ["quiet", "full"])
                else:
                    self.assertIsNone(constraint_description)

                self.assertEqual(
                    reader.await_args.kwargs["not_after"],
                    model.complete.await_args_list[0].kwargs["not_after"],
                )
