"""Useful Attempt output shares identity while respecting per-origin facts."""

from dataclasses import replace
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, sensitivity

from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings
from provider_core.interpreter import InterpretationFailed
from tests.fakes.attempt_store import admission, record
from tests.fakes.outcomes import FailureCode


class DiagnosticReportingTests(unittest.TestCase):
    def test_nested_rejections_preserve_retained_identity_and_permitted_facts(self):
        from dataclasses import dataclass
        from typing import Annotated
        from pydantic import Field
        from nmr_diagnostics import DiagnosticCodec, render, snapshot
        from provider_core.conversation_errors import ToolRejected
        from provider_core.diagnostic_reporting import capture_diagnostic
        from provider_core.payload import JsonDataclassCodec, PayloadRejected

        @dataclass(frozen=True)
        class ScientificInput:
            n_samples: Annotated[int, Field(le=10)]

        codec = JsonDataclassCodec(format="test.nested-input.v1", value_type=ScientificInput)
        secret = "UNLABELLED-NESTED-CREDENTIAL"

        def rejected(kind):
            if kind == "tool":
                with sensitivity(Sensitivity.INPUT, independent=True):
                    expected_points = 128
                    private_value = secret
                    original = DiagnosticError(t"{expected_points=}; {private_value=}")

                error = ToolRejected(original, diagnostic_secrets=(secret,))

                return (
                    error,
                    error.retained_diagnostic(),
                    "expected_points=128",  # machine-string: Exact rendered field proves retained identity and permitted facts.
                )

            try:
                codec.decode(b'{"n_samples":1000}')
            except PayloadRejected as error:
                return (error, error.retained_diagnostic(), "less than or equal to 10")

            self.fail("The real codec must reject the invalid scientific input")

        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign_count = 937
            foreign_origin = snapshot(DiagnosticError(t"{foreign_count=}")).origin

        for kind in ("tool", "payload"):
            for nesting in ("direct", "cause", "context", "group", "double", "cycle", "self", "pair"):
                with self.subTest(kind=kind, nesting=nesting):
                    (error, retained, expected_text) = rejected(kind)

                    if nesting == "direct":
                        outer = error
                    elif nesting == "self":
                        outer = error
                        error.__cause__ = error
                    elif nesting == "pair":
                        outer = ToolRejected(error, diagnostic_secrets=(secret,))
                        outer.__cause__ = error
                        error.__cause__ = outer
                    elif nesting == "group":
                        outer = ExceptionGroup("Nested scientific refusal", [error])
                    else:
                        outer = RuntimeError("Scientific preparation failed")

                        if nesting == "context":
                            outer.__context__ = error
                            outer.__suppress_context__ = False
                        else:
                            outer.__cause__ = ToolRejected(ToolRejected(error)) if nesting == "double" else error

                            if nesting == "cycle":
                                error.__cause__ = outer

                    captured = capture_diagnostic(outer, diagnostic_secrets=(secret,))
                    captured = DiagnosticCodec().decode(DiagnosticCodec().encode(captured))

                    self.assertNotIn("Diagnostic capture unavailable", render(captured))
                    pending = [captured]
                    matches = []

                    while pending:
                        node = pending.pop()

                        if node.occurrence == retained.occurrence:
                            matches.append(node)

                        pending.extend(node.children)

                        if node.cause is not None:
                            pending.append(node.cause)

                        if node.context is not None:
                            pending.append(node.context)

                    self.assertTrue(matches, "The original retained occurrence disappeared")

                    for node in matches:
                        self.assertEqual(retained.error_type, node.error_type)
                        allowed = frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT})
                        admitted = render(node, allowed=allowed, origins=frozenset({retained.origin}))
                        foreign = render(node, allowed=allowed, origins=frozenset({foreign_origin}))

                        self.assertIn(expected_text, admitted)
                        self.assertNotIn(expected_text, foreign)
                        self.assertNotIn(secret, admitted)
                        self.assertNotIn(secret, foreign)

    def test_native_and_remote_reports_obey_destination_categories(self):
        from provider_core.diagnostics import failure_evidence, failure_evidence_json
        from provider_core.process_wire import pack, unpack

        original = ValueError("EXTERNAL-MESSAGE PRIVATE-CREDENTIAL")

        original.add_note("EXTERNAL-NOTE PRIVATE-CREDENTIAL")
        original.__cause__ = OSError(2, "external cause")
        remote = unpack(pack(original))

        def owner_details(error, text, diagnostic_window):
            return {"job_ref": "INPUT-JOB", "location": "OPERATOR-LOCATION", "message": "REVIEWED-OWNER-MESSAGE"}

        for failure in (original, remote):
            for categories in ([], ["public"], ["operator"], ["input"], ["external"]):
                with self.subTest(remote=(failure is remote), categories=categories):
                    reporting = ReportingSettings.from_config(
                        {
                            "logging": {"level": "INFO"},
                            "diagnostics": {"operator": categories},
                        }
                    )

                    options = dict(secrets=("PRIVATE-CREDENTIAL",), reporting=reporting, describe_owner=owner_details)
                    report = failure_evidence(failure, **options)
                    encoded = failure_evidence_json(failure, maximum_bytes=65536, **options)

                    self.assertEqual(report, json.loads(encoded))
                    rendered = encoded.decode()

                    self.assertEqual("EXTERNAL-NOTE" in rendered, "external" in categories)

                    if failure is remote:
                        self.assertEqual("EXTERNAL-MESSAGE" in rendered, "external" in categories)
                    else:
                        self.assertEqual("REVIEWED-OWNER-MESSAGE" in rendered, "operator" in categories)

                    self.assertEqual("OPERATOR-LOCATION" in rendered, "operator" in categories)
                    self.assertEqual("INPUT-JOB" in rendered, "input" in categories)
                    self.assertNotIn("PRIVATE-CREDENTIAL", rendered)
                    self.assertIn("relationships", report)
                    self.assertEqual("ValueError", report["exception_type"])

    def test_related_failures_share_one_explicit_node_budget(self):
        from provider_core.diagnostics import failure_evidence

        failures = [ValueError(str(index)) for index in range(100)]
        original = ExceptionGroup("many failures", failures)
        report = failure_evidence(original, secrets=())

        self.assertEqual(63, len(report["relationships"]))
        self.assertTrue(report["additional_relationships_omitted"])
        self.assertEqual(63, report["relationships"][-1]["failure"]["exception_id"])

    def test_remote_message_cannot_inherit_an_owner_snapshot_projection(self):
        from provider_core.diagnostics import failure_evidence
        from provider_core.process_wire import pack, unpack

        remote = unpack(pack(ValueError("EXTERNAL-MESSAGE")))

        with sensitivity(Sensitivity.PUBLIC):
            owner_snapshot = DiagnosticSnapshot.from_message("Reviewed owner detail")

        def owner_details(error, text, diagnostic_window):
            return {"message": owner_snapshot, "remote_type": owner_snapshot}

        reporting = ReportingSettings.from_config(
            {
                "logging": {"level": "INFO"},
                "diagnostics": {"operator": ["public"]},
            }
        )

        report = failure_evidence(remote, secrets=(), reporting=reporting, describe_owner=owner_details)

        self.assertNotIn("EXTERNAL-MESSAGE", json.dumps(report))
        self.assertNotIn("remote_type", report)

    def test_later_reports_reload_policy_without_changing_an_existing_report(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "provider.toml"

            source.write_text(
                '[logging]\n'
                'level = "INFO"\n'
                '[diagnostics]\n'
                'operator = ["public", "external"]\n'
                'job = ["public"]\n'
                'model = ["public"]\n'
            )

            first_policy = ReportingSettings.load(source)

            first_outcome = AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Cannot read spectrum.",
                error=ValueError("EXTERNAL-DETAIL PRIVATE-CREDENTIAL"),
                reporting=first_policy,
                diagnostic_secrets=("PRIVATE-CREDENTIAL",),
            )

            source.write_text(
                '[logging]\n'
                'level = "WARNING"\n'
                '[diagnostics]\n'
                'operator = ["public"]\n'
                'job = ["public"]\n'
                'model = ["public"]\n'
            )

            second_policy = ReportingSettings.load(source)

            second_outcome = AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Cannot read spectrum.",
                error=ValueError("EXTERNAL-DETAIL PRIVATE-CREDENTIAL"),
                reporting=second_policy,
                diagnostic_secrets=("PRIVATE-CREDENTIAL",),
            )

        acknowledged = acknowledge_start(record(), admission())
        rendered_reports = []

        for outcome in (first_outcome, second_outcome):
            bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=outcome.reporting)

            rendered_reports.append(
                bound
                .operator_payload(
                    acknowledged,
                    outcome_summary=outcome.message,
                    failure_code=outcome.code.value,
                    maximum_bytes=4096
                )
                .decode()
            )

            self.assertNotIn(b"PRIVATE-CREDENTIAL", outcome.evidence.content)

        self.assertIn("EXTERNAL-DETAIL", rendered_reports[0])
        self.assertNotIn("EXTERNAL-DETAIL", rendered_reports[1])
        self.assertNotIn("PRIVATE-CREDENTIAL", "".join(rendered_reports))
        self.assertEqual("WARNING", second_policy.logging_level_name)

    def test_tool_error_keeps_evidence_until_its_conversation_selects_policy(self):
        from provider_core.conversation_errors import ToolRejected

        rejection = ToolRejected(ValueError("EXTERNAL-TOOL-DETAIL PRIVATE-CREDENTIAL"))

        reporting = ReportingSettings.from_config(
            {
                "logging": {"level": "INFO"},
                "diagnostics": {"operator": ["public", "external"], "job": ["public"], "model": ["public"]},
            }
        )

        outcome = AnalysisFailure(
            code=FailureCode.INPUT_REJECTED,
            message="Cannot use tool result.",
            error=rejection,
            reporting=reporting,
            diagnostic_secrets=("PRIVATE-CREDENTIAL",),
        )

        acknowledged = acknowledge_start(record(), admission())

        operator_report = AttemptDiagnostic(acknowledged, outcome.error, reporting=outcome.reporting).operator_payload(
            acknowledged,
            outcome_summary=outcome.message,
            failure_code=outcome.code.value,
            maximum_bytes=4096,
        )

        self.assertIn(b"EXTERNAL-TOOL-DETAIL", operator_report)
        self.assertNotIn(b"PRIVATE-CREDENTIAL", operator_report)
        self.assertNotIn(b"PRIVATE-CREDENTIAL", outcome.evidence.content)

    def test_interpreter_allocation_facts_remain_operator_only(self):
        original = InterpretationFailed(((2, ValueError("PRIVATE-MODEL")),), ((7, 11, ValueError("PRIVATE-TURN")),))
        outcome = AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot interpret input", error=original)
        acknowledged = acknowledge_start(record(), admission())
        bound = AttemptDiagnostic(acknowledged, outcome.error)

        operator = (
            bound
            .operator_payload(
                acknowledged,
                outcome_summary=outcome.message,
                failure_code=outcome.code.value,
                maximum_bytes=4096
            )
            .decode()
        )

        self.assertIn("failed_model_visits", operator)
        self.assertIn("correction_locations", operator)
        self.assertIn("[7, 11]", operator)
        self.assertNotIn("PRIVATE", operator)
        self.assertNotIn("correction_locations", json.dumps(bound.job_diagnostic(acknowledged)))

    def test_structured_job_view_keeps_facts_and_identity_without_operator_or_secret_values(self):
        from provider_core.validation.upstream.nmr.v1.failure_diagnostic import canonical_diagnostic

        outcome = self.outcome()
        acknowledged = acknowledge_start(record(), admission())
        bound = AttemptDiagnostic(acknowledged, outcome.error, diagnostic_secrets=("UNLABELLED-CONFIGURED-CREDENTIAL",))
        document = bound.job_diagnostic(acknowledged)
        encoded = canonical_diagnostic(document)

        self.assertEqual(outcome.error.occurrence, document["nodes"][0]["occurrence"])
        self.assertLessEqual(len(encoded), 4096)

        facts = [
            part["value"]
            for part in document["nodes"][0]["message"]
            if (type(part) is dict) and ("value" in part)
        ]

        self.assertIn(128, facts)
        self.assertIn(127, facts)
        self.assertNotIn(b"OPERATOR-LOCATION", encoded)
        self.assertNotIn(b"UNLABELLED-CONFIGURED-CREDENTIAL", encoded)

    def test_projection_failure_reaches_the_execution_owner(self):
        outcome = self.outcome()
        acknowledged = acknowledge_start(record(), admission())
        original = ValueError("PRIVATE")

        with (
            patch("provider_core.diagnostic_reporting.project", side_effect=original),
            self.assertRaises(ValueError) as failed,
        ):
            AttemptDiagnostic(acknowledged, outcome.error).job_diagnostic(acknowledged)

        self.assertIs(original, failed.exception)

    def test_projection_schema_drift_reaches_the_execution_owner(self):
        from provider_core.response_json import ResponseRejected

        outcome = self.outcome()
        acknowledged = acknowledge_start(record(), admission())

        with (
            patch("provider_core.diagnostic_reporting.project", return_value={"unexpected": "PRIVATE"}),
            self.assertRaises(ResponseRejected),
        ):
            AttemptDiagnostic(acknowledged, outcome.error).job_diagnostic(acknowledged)

    def test_wire_acknowledgement_distinguishes_boolean_from_integer_facts(self):
        from copy import deepcopy
        from provider_core.response_json import ResponseRejected
        from provider_core.validation.upstream.nmr.v1.attempt_response import read_fail
        from tests.fakes.attempts import fail_response

        with sensitivity(Sensitivity.INPUT):
            got_points = 1

            outcome = AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Cannot read input",
                error=DiagnosticError(t"{got_points=}")
            )

        acknowledged = acknowledge_start(record(), admission())
        document = AttemptDiagnostic(acknowledged, outcome.error).job_diagnostic(acknowledged)
        altered = deepcopy(document)
        altered["nodes"][0]["message"][1]["value"] = True

        response = fail_response(
            failure_code=outcome.code.value,
            failure_message=outcome.message,
            failure_diagnostic=altered
        )

        with self.assertRaises(ResponseRejected):
            read_fail(
                response,
                execution_attempt_ref=acknowledged.admission.execution_attempt_ref,
                failure_code=outcome.code.value,
                failure_message=outcome.message,
                failure_diagnostic=document,
            )

    def test_foreign_unicode_text_is_withheld_from_actual_operator_payload(self):
        for error in (
            UnicodeDecodeError("PRIVATE-CODEC", b"private", 1, 3, "PRIVATE-REASON"),
            UnicodeEncodeError("PRIVATE-CODEC", "private", 1, 3, "PRIVATE-REASON"),
        ):
            outcome = AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Cannot decode input as UTF-8.",
                error=error
            )

            acknowledged = acknowledge_start(record(), admission())
            bound = AttemptDiagnostic(acknowledged, outcome.error)

            operator = (
                bound
                .operator_payload(
                    acknowledged,
                    outcome_summary=outcome.message,
                    failure_code=outcome.code.value,
                    maximum_bytes=4096
                )
                .decode()
            )

            self.assertNotIn("PRIVATE", operator)
            self.assertNotIn(b"PRIVATE", outcome.evidence.content)
            self.assertIn("start", operator)
            self.assertIn("end", operator)
            self.assertIn("Cannot decode input as UTF-8.", operator)

    def outcome(self):
        with sensitivity(Sensitivity.INPUT):
            expected_points = 128
            got_points = 127
            location = Sensitive("OPERATOR-LOCATION", Sensitivity.OPERATOR)
            configured_value = "UNLABELLED-CONFIGURED-CREDENTIAL"
            error = DiagnosticError(t"{expected_points=} but {got_points=}; {location=}; {configured_value=}")

        return AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot decode spectrum.", error=error)

    def test_useful_job_view_and_operator_view_share_occurrence(self):
        outcome = self.outcome()
        acknowledged = acknowledge_start(record(), admission())
        bound = AttemptDiagnostic(acknowledged, outcome.error, diagnostic_secrets=("UNLABELLED-CONFIGURED-CREDENTIAL",))
        public = bound.job_text(acknowledged, outcome_summary=outcome.message)

        private = (
            bound
            .operator_payload(
                acknowledged,
                outcome_summary=outcome.message,
                failure_code=outcome.code.value,
                maximum_bytes=4096
            )
            .decode()
        )

        for view in (public, private):
            self.assertIn("expected_points=128", view)
            self.assertIn("got_points=127", view)
            self.assertIn(outcome.error.occurrence, view)
            self.assertNotIn("UNLABELLED-CONFIGURED-CREDENTIAL", view)

        self.assertNotIn("OPERATOR-LOCATION", public)
        self.assertIn("OPERATOR-LOCATION", private)
        self.assertLessEqual(len(public), 1024)

    def test_binding_cannot_be_reused_under_another_attempt(self):
        acknowledged = acknowledge_start(record(), admission())
        bound = AttemptDiagnostic(acknowledged, self.outcome().error)

        other = replace(
            acknowledged,
            admission=replace(acknowledged.admission, execution_attempt_ref="execution_attempt:sha256:" + "b" * 64),
        )

        with self.assertRaises(ValueError):
            bound.job_text(other, outcome_summary="Cannot decode spectrum.")

    def test_foreign_read_cause_is_not_adopted_by_outer_scope(self):
        with sensitivity(Sensitivity.INPUT):
            foreign_value = "OTHER-SOURCE-CANARY"
            foreign = DiagnosticError(t"{foreign_value=}")

        with sensitivity(Sensitivity.INPUT):
            expected_points = 128
            outer = DiagnosticError(t"{expected_points=}")

        outer.__cause__ = foreign
        outcome = AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot decode spectrum.", error=outer)
        acknowledged = acknowledge_start(record(), admission())
        view = AttemptDiagnostic(acknowledged, outcome.error).job_text(acknowledged, outcome_summary=outcome.message)

        self.assertIn("128", view)
        self.assertIn("Caused by", view)
        self.assertNotIn("OTHER-SOURCE-CANARY", view)
        self.assertIn("withheld: source", view)

    def test_interpreter_owned_collections_survive_without_native_frames(self):
        error = InterpretationFailed(((1, ValueError("opaque native cause")),), ())
        outcome = AnalysisFailure(code=FailureCode.INTERPRETER_FAILED, message="Cannot interpret input.", error=error)

        self.assertIs(type(outcome.error.children[0]), DiagnosticSnapshot)
        self.assertEqual("ValueError", outcome.error.children[0].error_type)
        self.assertNotIn(b"opaque native cause", outcome.evidence.content)

    def test_reviewed_native_owner_facts_remain_useful_to_the_operator(self):
        from provider_core.chat_errors import ChatFailed
        from types import SimpleNamespace

        native = ChatFailed(
            "http_status",
            "PRIVATE-ARGUMENT-TEXT",
            response=SimpleNamespace(
                status=503,
                headers=((b"x-request-id", b"request:fixture"), (b"authorization", b"PRIVATE-HEADER")),
            ),
        )

        outcome = AnalysisFailure(code=FailureCode.INTERPRETER_FAILED, message="Cannot interpret input.", error=native)
        acknowledged = acknowledge_start(record(), admission())
        bound = AttemptDiagnostic(acknowledged, outcome.error)

        operator = (
            bound
            .operator_payload(
                acknowledged,
                outcome_summary=outcome.message,
                failure_code=outcome.code.value,
                maximum_bytes=4096
            )
            .decode()
        )

        public = bound.job_text(acknowledged, outcome_summary=outcome.message)

        for useful in ("http_status", "503", "request:fixture"):
            self.assertIn(useful, operator)
            self.assertNotIn(useful, public)

        self.assertNotIn("PRIVATE", operator)
        self.assertNotIn(b"PRIVATE", outcome.evidence.content)
        self.assertEqual("ChatFailed", outcome.error.error_type)
        self.assertEqual((), outcome.error.children)

    def test_service_correction_reports_follow_configured_operator_categories(self):
        from provider_core.conversation_errors import ToolRejected
        from provider_core.diagnostics import failure_evidence
        import json

        with sensitivity(Sensitivity.INPUT, independent=True):
            got_points = 127
            rejection = ToolRejected(DiagnosticError(t"{got_points=}"))

        failure = InterpretationFailed((), ((1, 1, rejection.error),))

        for include_input in (False, True):
            with self.subTest(include_input=include_input):
                reporting = ReportingSettings.from_config(
                    {
                        "logging": {"level": "INFO"},
                        "diagnostics": {
                            "operator": ["public", "operator", "input"] if include_input else ["public", "operator"]
                        },
                    }
                )

                report = json.dumps(failure_evidence(failure, secrets=(), reporting=reporting))

                self.assertIn(rejection.error.occurrence, report)

                if include_input:
                    self.assertIn("127", report)
                else:
                    self.assertNotIn("127", report)

    def test_forwarded_native_rejection_is_not_captured_again_from_its_chain(self):
        from provider_core.conversation_errors import ToolRejected
        from provider_core.payload import PayloadRejected

        for original in (
            ValueError("native error"),
            PayloadRejected("n_samples should be at most 10", code=PayloadRejected.Code.INVALID_VALUE),
        ):
            try:
                raise ToolRejected(original) from original
            except ToolRejected as rejection:
                captured = rejection.retained_diagnostic()

            self.assertEqual(type(original).__name__, captured.error_type)
            self.assertIsNone(captured.cause)

            if type(original) is PayloadRejected:
                self.assertEqual(original.retained_diagnostic().occurrence, captured.occurrence)

    def test_codec_constraints_reach_api_and_correction_from_the_same_original_failure(self):
        from dataclasses import dataclass
        from typing import Annotated
        from pydantic import Field
        from nmr_diagnostics import render
        from provider_core.conversation_errors import ToolRejected
        from provider_core.payload import JsonDataclassCodec, PayloadRejected

        @dataclass(frozen=True)
        class ScientificInput:
            n_samples: Annotated[int, Field(le=10)]

        codec = JsonDataclassCodec(format="test.input.v1", value_type=ScientificInput)

        try:
            codec.decode(b'{"n_samples":1000}')
        except PayloadRejected as original:
            correction = ToolRejected(original).retained_diagnostic()

            outcome = AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Scientific input was rejected.",
                error=original
            )
        else:
            self.fail("The invalid input did not cross the real codec refusal boundary")

        self.assertEqual(correction.occurrence, outcome.error.occurrence)
        self.assertEqual(correction.cause.occurrence, outcome.error.cause.occurrence)
        self.assertEqual("PayloadRejected", outcome.error.error_type)
        self.assertEqual("ValidationError", outcome.error.cause.error_type)
        acknowledged = acknowledge_start(record(), admission())

        job_text = AttemptDiagnostic(acknowledged, outcome.error).job_text(
            acknowledged,
            outcome_summary=outcome.message
        )

        for view in (
            job_text,
            render(
                correction,
                allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}),
                origins=frozenset({correction.origin}),
            ),
        ):
            self.assertIn("n_samples", view)
            self.assertIn("less than or equal to 10", view)
            self.assertNotIn('"input"', view)

    def test_operator_codec_field_paths_follow_configured_categories(self):
        from dataclasses import dataclass
        from provider_core.diagnostics import failure_evidence
        from provider_core.payload import JsonDataclassCodec, PayloadRejected

        @dataclass(frozen=True)
        class ScientificInput:
            n_samples: int

        codec = JsonDataclassCodec(format="test.input.v1", value_type=ScientificInput)

        try:
            codec.decode(b'{"n_samples": 1, "PRIVATE-FIELD-CANARY": 2}')
        except PayloadRejected as original:
            retained = original.retained_diagnostic()
            reports = []

            for include_input in (False, True):
                reporting = ReportingSettings.from_config(
                    {
                        "logging": {"level": "INFO"},
                        "diagnostics": {
                            "operator": ["public", "operator", "input"] if include_input else ["public", "operator"]
                        },
                    }
                )

                reports.append(failure_evidence(original, secrets=(), reporting=reporting))
        else:
            self.fail("The declared input schema accepted an extra field")

        for evidence in reports:
            self.assertEqual(retained.occurrence, evidence["diagnostic"]["diagnostic_ref"])
            self.assertEqual(PayloadRejected.Code.INVALID_VALUE.value, evidence["code"])

        self.assertEqual("ValidationError", retained.cause.error_type)
        self.assertNotIn("PRIVATE-FIELD-CANARY", json.dumps(reports[0]))
        self.assertIn("PRIVATE-FIELD-CANARY", json.dumps(reports[1]))

    def test_terminalizing_a_tool_rejection_reuses_its_original_diagnostic(self):
        from provider_core.conversation_errors import ToolRejected

        with sensitivity(Sensitivity.INPUT, independent=True):
            expected_points = 128
            got_points = 127
            rejection = ToolRejected(DiagnosticError(t"{expected_points=} but {got_points=}"))

        outcome = AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot accept input.", error=rejection)

        self.assertEqual(rejection.error.occurrence, outcome.error.occurrence)
        acknowledged = acknowledge_start(record(), admission())
        view = AttemptDiagnostic(acknowledged, outcome.error).job_text(acknowledged, outcome_summary=outcome.message)

        self.assertIn("expected_points=128", view)
        self.assertIn("got_points=127", view)

    def test_capture_failure_does_not_change_selected_outcome(self):
        with patch("provider_core.diagnostic_reporting.snapshot", side_effect=ValueError("capture failed")):
            outcome = self.outcome()

        self.assertIs(FailureCode.INPUT_REJECTED, outcome.code)
        self.assertTrue(outcome.error.omitted)

    def test_malformed_occurrence_cannot_poison_the_minimum_fallback(self):
        original = replace(self.outcome().error, occurrence="x" * 32)
        outcome = AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot decode spectrum.", error=original)

        self.assertIs(FailureCode.INPUT_REJECTED, outcome.code)
        self.assertTrue(outcome.error.omitted)
        self.assertNotEqual(original.occurrence, outcome.error.occurrence)

    def test_reduction_preserves_occurrence_and_reports_omission(self):
        outcome = self.outcome()
        acknowledged = acknowledge_start(record(), admission())
        view = AttemptDiagnostic(acknowledged, outcome.error).job_text(acknowledged, outcome_summary="x" * 2000)

        self.assertEqual(1024, len(view))
        self.assertIn(outcome.error.occurrence, view)
        self.assertIn("details omitted", view)
