"""Useful Attempt output shares identity while respecting per-origin facts."""

from dataclasses import replace
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, sensitivity, snapshot

from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings
from provider_core.interpreter import InterpretationFailed
from tests.fakes.attempt_store import admission, record
from tests.fakes.outcomes import FailureCode


class DiagnosticReportingTests(unittest.TestCase):
    def test_overlapping_credentials_leave_no_fragments_in_admitted_reports(self):
        """A replacement must not hide the start of another protected spelling."""
        from provider_core.diagnostics import operator_redactor

        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings()
        secrets = ("LEFT-private-SHARED", "SHARED-RIGHT", "Bearer KNOWN")
        text = "Check the axis.\nLEFT-private-SHARED-RIGHT and Bearer KNOWN-tail"
        expected = "Check the axis.\n[redacted] and [redacted]"
        with sensitivity(Sensitivity.PUBLIC):
            error = DiagnosticError(t"{text}")

        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED, message="Check the input.", error=error,
            reporting=reporting, diagnostic_secrets=secrets,
        )
        bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
        surfaces = (
            outcome.evidence.content.decode(),
            bound.job_text(acknowledged, outcome_summary=outcome.message),
            json.dumps(bound.job_diagnostic(acknowledged)),
        )
        for surface in surfaces:
            self.assertIn("Check the axis.", surface)
            for fragment in ("LEFT-", "SHARED", "-RIGHT", "KNOWN", "-tail"):
                self.assertNotIn(fragment, surface)

        self.assertEqual(expected, operator_redactor(secrets=secrets)(text))

    def test_echo_and_log_redaction_cover_repeated_and_quoted_matches(self):
        from provider_core.diagnostic_text import without_echoes
        from provider_core.diagnostics import operator_redactor

        spelling = "axis-axis"
        repeated = "axis-" * 4096 + "axis"
        text = f"Check the units.\n{repeated}\tRetry."
        redact = operator_redactor(secrets=(spelling, "password"))

        self.assertEqual("Check the units.\n[redacted]\tRetry.", redact(text))
        self.assertEqual("Check the units. [redacted] Retry.", without_echoes(text, (spelling, spelling)))
        self.assertNotIn("PRIVATE", redact(r'password="quoted \"PRIVATE\" value"'))
        self.assertEqual("[redacted]", redact(spelling * 4096))

    def test_truncated_quoted_field_does_not_disclose_its_tail(self):
        from provider_core.diagnostic_text import redact_credential_fields

        for value in ('"private suffix', "'private suffix\\", r'"private \"suffix'):
            self.assertEqual("Check units. token=[redacted]", redact_credential_fields(f"Check units. token={value}"))
        self.assertEqual(
            "token=[redacted] Check units.",
            redact_credential_fields('token="private suffix" Check units.'),
        )

    def test_flat_sources_project_separately_without_foreign_or_secret_values(self):
        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings()
        credential = "UNLABELLED-SOURCE-KEY-9f31"

        with sensitivity(Sensitivity.INPUT, independent=True):
            (expected_points, private_value) = (128, credential)
            operator_fact = Sensitive("OPERATOR_SOURCE_FIELD", Sensitivity.OPERATOR)
            external_fact = Sensitive("EXTERNAL_SOURCE_FIELD", Sensitivity.EXTERNAL)
            secret_fact = Sensitive("SECRET_SOURCE_FIELD", Sensitivity.SECRET)

            first = snapshot(
                DiagnosticError(
                    t"{expected_points=}; {private_value=}; {operator_fact=}; {external_fact=}; {secret_fact=}"
                )
            )

        with sensitivity(Sensitivity.INPUT, independent=True):
            member_count = 2
            second = snapshot(DiagnosticError(t"{member_count=}"))

        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign_fact = "FOREIGN_JOB_POINTS_937"
            foreign = snapshot(DiagnosticError(t"{foreign_fact=}"))

        first = replace(first, cause=foreign)

        branches = (
            AttemptDiagnostic(
                acknowledged,
                first,
                reporting=ReportingSettings(logging_level_name="DEBUG"),
                diagnostic_secrets=(credential,),
            ),
            AttemptDiagnostic(acknowledged, second, reporting=reporting),
        )

        with sensitivity(Sensitivity.PUBLIC):
            mirrored_credential = credential
            primary = snapshot(DiagnosticError(t"Interpretation stopped before science. {mirrored_credential=}"))

        primary = replace(primary, children=(replace(foreign, occurrence=second.occurrence, origin=second.origin),))

        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED,
            message="Interpretation stopped before science.",
            error=primary,
            reporting=reporting,
            input_diagnostics=branches,
        )

        self.assertIs(branches[0], outcome.input_diagnostics[0])
        from nmr_diagnostics import render

        self.assertNotIn(credential, render(outcome.error, allowed=frozenset(Sensitivity) - {Sensitivity.SECRET}))
        self.assertNotIn(credential.encode(), outcome.evidence.content)

        bound = AttemptDiagnostic(
            acknowledged,
            outcome.error,
            reporting=reporting,
            input_diagnostics=outcome.input_diagnostics
        )

        document = bound.job_diagnostic(acknowledged)
        text = bound.job_text(acknowledged, outcome_summary="Primary failure. " + "x" * 768, maximum_characters=768)

        for surface in (text, json.dumps(document)):
            self.assertIn("expected_points", surface)
            self.assertIn("128", surface)
            self.assertIn("member_count", surface)
            self.assertNotIn(foreign_fact, surface)
            self.assertNotIn(credential, surface)

            for disallowed in ("OPERATOR_SOURCE_FIELD", "EXTERNAL_SOURCE_FIELD", "SECRET_SOURCE_FIELD"):
                self.assertNotIn(disallowed, surface)

        self.assertLessEqual(len(text), 768)
        self.assertIn(outcome.error.occurrence, text)
        self.assertEqual(outcome.error.occurrence, document["nodes"][0]["occurrence"])
        self.assertIs(first, branches[0].failure_snapshot)
        rejection = branches[0].tool_rejection(acknowledged)

        feedback = render(
            rejection.retained_diagnostic(),
            allowed=reporting.diagnostic_categories.model_categories,
            origins=rejection.input_origins,
        )

        self.assertIn("expected_points=128", feedback)
        self.assertNotIn(foreign_fact, feedback)
        self.assertNotIn(credential, feedback)
        plain = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
        empty = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting, input_diagnostics=())

        self.assertEqual(
            plain.job_text(acknowledged, outcome_summary=outcome.message),
            empty.job_text(acknowledged, outcome_summary=outcome.message),
        )

        self.assertEqual(plain.job_diagnostic(acknowledged), empty.job_diagnostic(acknowledged))

    def test_input_sources_reject_other_owners_policies_and_nested_branches(self):
        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings()

        with sensitivity(Sensitivity.INPUT, independent=True):
            count = 128
            source = snapshot(DiagnosticError(t"{count=}"))

        from tests.fakes.attempts import retained_start

        other_pending = replace(
            acknowledged.start,
            input=replace(acknowledged.start.input, job_ref="job:other"),
            body=retained_start(job_ref="job:other"),
        )

        other_job = replace(
            acknowledged,
            start=other_pending,
            admission=replace(acknowledged.admission, job_ref="job:other")
        )

        other_attempt = replace(
            acknowledged,
            admission=replace(acknowledged.admission, execution_attempt_ref="execution_attempt:sha256:" + "b" * 64),
        )

        other_scope = replace(
            acknowledged,
            start=replace(
                acknowledged.start,
                scope=replace(acknowledged.start.scope, generation_id="generation:other")
            ),
        )

        policies = [
            ReportingSettings.from_config({"logging": {"level": "INFO"}, "diagnostics": {destination: ["public"]}})
            for destination in ("job", "model", "operator")
        ]

        for (owner, policy) in [
            (other_job, reporting),
            (other_attempt, reporting),
            (other_scope, reporting),
            *(
                (acknowledged, policy)
                for policy in policies
            ),
        ]:
            with self.subTest(owner=owner, policy=policy):
                branch = AttemptDiagnostic(owner, source, reporting=policy)

                with self.assertRaises(ValueError):
                    AttemptDiagnostic(acknowledged, source, reporting=reporting, input_diagnostics=(branch,))

                if owner != acknowledged:
                    with self.assertRaises(ValueError):
                        branch.tool_rejection(acknowledged)

        flat = AttemptDiagnostic(acknowledged, source, reporting=reporting)
        container = AttemptDiagnostic(acknowledged, source, reporting=reporting, input_diagnostics=(flat,))

        with self.assertRaises(ValueError):
            AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="Cannot prepare input.",
                error=source,
                reporting=reporting,
                input_diagnostics=(container,),
            )

        with self.assertRaises(ValueError):
            AttemptDiagnostic(acknowledged, source, reporting=reporting, input_diagnostics=(container,))

    def test_source_branch_does_not_borrow_the_primary_input_origin(self):
        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings()

        with sensitivity(Sensitivity.INPUT, independent=True):
            main_count = 11
            primary = snapshot(DiagnosticError(t"{main_count=}"))
            foreign_value = "UNADMITTED-PRIMARY-ORIGIN-IN-SOURCE-BRANCH"
            unrelated = snapshot(DiagnosticError(t"{foreign_value=}"))

        with sensitivity(Sensitivity.INPUT, independent=True):
            selected_count = 42
            selected = snapshot(DiagnosticError(t"{selected_count=}"))

        selected = replace(selected, cause=unrelated)
        source = AttemptDiagnostic(acknowledged, selected, reporting=reporting)
        bound = AttemptDiagnostic(acknowledged, primary, reporting=reporting, input_diagnostics=(source,))

        for surface in (
            bound.job_text(acknowledged, outcome_summary="Cannot prepare input."),
            json.dumps(bound.job_diagnostic(acknowledged)),
        ):
            self.assertIn("main_count", surface)
            self.assertIn("selected_count", surface)
            self.assertNotIn(foreign_value, surface)

    def test_many_large_sources_keep_valid_bounded_views_and_truthful_omissions(self):
        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings()

        with sensitivity(Sensitivity.INPUT, independent=True):
            long_value = "\U0001f600" * 512
            source = snapshot(DiagnosticError(t"{long_value=}"))

        branches = tuple(AttemptDiagnostic(acknowledged, source, reporting=reporting) for _ in range(40))
        primary = snapshot(DiagnosticError(t"Preparation failed."))
        primary = replace(primary, children=(source,) * 20)
        bound = AttemptDiagnostic(acknowledged, primary, reporting=reporting, input_diagnostics=branches)
        document = bound.job_diagnostic(acknowledged)

        from provider_core.validation.upstream.nmr.v1.failure_diagnostic import (
            canonical_diagnostic,
            require_failure_diagnostic,
        )

        require_failure_diagnostic(document)
        self.assertLessEqual(len(canonical_diagnostic(document)), 4096)
        self.assertLessEqual(len(document["nodes"]), 16)
        self.assertTrue(document["nodes"][0]["omitted"])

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

    def test_structured_job_view_withholds_categories_unsupported_by_its_wire_contract(self):
        from provider_core.validation.upstream.nmr.v1.failure_diagnostic import require_failure_diagnostic

        acknowledged = acknowledge_start(record(), admission())
        credential = "KNOWN-DIAGNOSTIC-CREDENTIAL-8f5c"

        reporting = ReportingSettings.from_config(
            {
                "logging": {"level": "INFO"},
                "diagnostics": {
                    "operator": ["public"],
                    "job": ["public", "input", "operator", "external"],
                    "model": ["public", "input"],
                },
            }
        )

        with sensitivity(Sensitivity.INPUT, independent=True):
            selected_points = 64
            source_operator = Sensitive("SOURCE-OPERATOR-DETAIL", Sensitivity.OPERATOR)
            source_external = Sensitive("SOURCE-EXTERNAL-DETAIL", Sensitivity.EXTERNAL)
            source_credential = credential

            selected_source = snapshot(
                DiagnosticError(t"{selected_points=}; {source_operator=}; {source_external=}; {source_credential=}")
            )

        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign_job_points = 999
            foreign_job = snapshot(DiagnosticError(t"{foreign_job_points=}"))

        selected_source = replace(selected_source, cause=foreign_job)

        source_view = AttemptDiagnostic(
            acknowledged,
            selected_source,
            reporting=reporting,
            diagnostic_secrets=(credential,),
        )

        with sensitivity(Sensitivity.PUBLIC):
            reviewed_count = 32
            job_operator = Sensitive("JOB-OPERATOR-DETAIL", Sensitivity.OPERATOR)
            job_external = Sensitive("JOB-EXTERNAL-DETAIL", Sensitivity.EXTERNAL)
            job_credential = credential

            primary = snapshot(
                DiagnosticError(t"{reviewed_count=}; {job_operator=}; {job_external=}; {job_credential=}")
            )

        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED,
            message="Interpretation stopped before science.",
            error=primary,
            reporting=reporting,
            diagnostic_secrets=(credential,),
            input_diagnostics=(source_view,),
        )

        bound = AttemptDiagnostic(
            acknowledged,
            outcome.error,
            reporting=outcome.reporting,
            input_diagnostics=outcome.input_diagnostics,
        )

        job_text = bound.job_text(acknowledged, outcome_summary=outcome.message)
        diagnostic = bound.job_diagnostic(acknowledged)

        require_failure_diagnostic(diagnostic)
        diagnostic_json = json.dumps(diagnostic)

        for admitted_detail in (
            "reviewed_count=32",
            "JOB-OPERATOR-DETAIL",
            "JOB-EXTERNAL-DETAIL",
            "selected_points=64",
            "SOURCE-OPERATOR-DETAIL",
            "SOURCE-EXTERNAL-DETAIL",
        ):
            self.assertIn(admitted_detail, job_text)

        self.assertIn("reviewed_count", diagnostic_json)
        self.assertIn("selected_points", diagnostic_json)
        self.assertNotIn("JOB-OPERATOR-DETAIL", diagnostic_json)
        self.assertNotIn("JOB-EXTERNAL-DETAIL", diagnostic_json)
        self.assertNotIn("SOURCE-OPERATOR-DETAIL", diagnostic_json)
        self.assertNotIn("SOURCE-EXTERNAL-DETAIL", diagnostic_json)

        self.assertEqual(
            [["foreign_job_points=", {"withheld": True}]],
            [
                node["message"]
                for node in diagnostic["nodes"]
                if node["message"][0] == "foreign_job_points="
            ],
        )

        self.assertNotIn(credential, job_text)
        self.assertNotIn(credential, diagnostic_json)
        self.assertNotIn("Structured diagnostic projection unavailable", diagnostic_json)

        for node in diagnostic["nodes"]:
            for part in node["message"]:
                if (type(part) is dict) and ("value" in part):
                    self.assertIn(part["category"], ("public", "input"))
                    self.assertNotEqual(foreign_job_points, part["value"])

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

    def test_last_model_outcome_distinguishes_service_failure_from_input_and_recovered_http_errors(self):
        from provider_core.chat_errors import ChatFailed
        from provider_core.conversation_errors import ConversationFailed
        from provider_core.failure_projection import job_summary

        acknowledged = acknowledge_start(record(), admission())
        for reason, explanation in (
            ("http_status", "interpretation service rejected"),
            ("exchange_failed", "HTTPS exchange"),
            ("service_wait_deadline", "time ran out"),
            ("model_deadline", "ran out of time"),
            ("invalid_response", "unsupported reply"),
            ("completion_limit", "incomplete"),
            ("request_limit", "too large to send"),
        ):
            failure = ChatFailed(reason, "PRIVATE-RESPONSE")
            failed_visit = (1, ConversationFailed("No successor", cause=failure))
            history = (failed_visit, (1, failure))
            for recovered in (False, True):
                visits = history + ((2, ConversationFailed("Correction limit")),) if recovered else history
                failure_report = InterpretationFailed(visits, ())
                if reason == "exchange_failed":
                    wrapper = DiagnosticError("Could not select an input representation.")
                    wrapper.__cause__ = failure_report
                    failure_report = wrapper

                outcome = AnalysisFailure(
                    code=FailureCode.INTERPRETER_FAILED,
                    message="Check the input.",
                    error=failure_report,
                    reporting=ReportingSettings.from_config(
                        {"logging": {"level": "INFO"}, "diagnostics": {"job": ["public", "input", "external"]}}
                    ),
                )
                # Standalone summaries agree with the selection used at delivery.
                self.assertEqual(outcome.message, job_summary(failure_report, "Check the input."))
                bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=outcome.reporting)

                message = bound.job_text(
                    acknowledged,
                    outcome_summary=outcome.message,
                    primary_failure_explained=outcome.primary_failure_explained,
                )

                self.assertIn("Check the input." if recovered else explanation, message.splitlines()[0])
                if recovered:
                    self.assertNotIn(explanation, message)
                else:
                    self.assertEqual(1, message.count(explanation))
                self.assertNotIn("PRIVATE-RESPONSE", message)
                self.assertNotIn("PRIVATE-RESPONSE", json.dumps(bound.job_diagnostic(acknowledged)))

    def test_interpreter_http_advice_distinguishes_temporary_unavailability_from_refusal(self):
        from types import SimpleNamespace
        from provider_core.chat_errors import ChatFailed
        from provider_core.conversation_errors import ConversationFailed

        for status in (403, 429, 503):
            response = SimpleNamespace(status=status, headers=(), body=b"PRIVATE-RESPONSE")
            failure = ChatFailed("http_status", "Request failed", response=response)
            error = InterpretationFailed(((1, ConversationFailed("No successor", cause=failure)),), ())

            self.assertEqual(status != 403, "Try again later" in error.job_advice)
            self.assertEqual(status == 403, "Contact the provider" in error.job_advice)
            self.assertNotIn("PRIVATE-RESPONSE", error.job_advice)

    def test_service_advice_survives_pre_captured_and_nested_provider_causes(self):
        from provider_core.chat_errors import ChatFailed
        from provider_core.conversation_errors import ConversationFailed
        from provider_core.interpreter import ModelReportedInterpretationProblem

        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings.from_config({
            "logging": {"level": "INFO"},
            "diagnostics": {"operator": ["public"], "job": ["public", "input", "external"], "model": ["public"]},
        })
        refusal = ModelReportedInterpretationProblem(model_summary="Earlier model report")
        failure = ConversationFailed("No successor", cause=ChatFailed("exchange_failed", "HTTPS failed"))
        exhausted = InterpretationFailed(((1, refusal), (2, failure)), ())
        unavailable = DiagnosticError("No interpreter available.")
        unavailable.__cause__ = exhausted
        wrapper = DiagnosticError("Preparation stopped.")
        wrapper.__cause__ = unavailable

        sibling = DiagnosticSnapshot.from_message("Interpreter endpoint failure.")
        sibling = replace(sibling, cause=snapshot(refusal))
        frozen = replace(snapshot(unavailable), children=(sibling,))

        def capture(failure: BaseException) -> DiagnosticSnapshot:
            self.assertIs(failure, unavailable)

            return frozen

        for (error, custom_capture) in ((frozen, None), (wrapper, None), (unavailable, capture)):
            outcome = AnalysisFailure(
                code=FailureCode.INTERPRETER_FAILED,
                message="Prediction did not start.",
                error=error,
                capture=custom_capture,
                reporting=reporting,
            )
            bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)

            text = bound.job_text(
                acknowledged,
                outcome_summary=outcome.message,
                primary_failure_explained=outcome.primary_failure_explained,
            )

            self.assertIn("HTTPS exchange", "\n".join(text.splitlines()[:3]))
            self.assertEqual(1, text.count("HTTPS exchange"))

            if custom_capture is not None:
                self.assertIn("HTTPS exchange", text.splitlines()[0])
                self.assertEqual(frozen.occurrence, outcome.error.occurrence)
                self.assertIn("InterpretationFailed", json.dumps(bound.job_diagnostic(acknowledged)))

            self.assertIn("No interpreter available.", text)
            self.assertNotIn("operator locations withheld", text)
            self.assertLess(len(text), 512)
            self.assertIn("Prediction did not start.", text)
            self.assertNotIn("Earlier model report", text)

    def test_failed_custom_capture_preserves_the_service_remedy_and_occurrence(self) -> None:
        """A capture failure cannot replace the outcome or publish its own exception text."""
        from provider_core.chat_errors import ChatFailed
        from provider_core.conversation_errors import ConversationFailed

        def unavailable_capture(failure: BaseException) -> DiagnosticSnapshot:
            self.assertIs(failure, exhausted)

            raise OSError("PRIVATE-CAPTURE")

        acknowledged = acknowledge_start(record(), admission())
        rejected = ChatFailed("http_status", "PRIVATE-RESPONSE")
        exhausted = InterpretationFailed(((1, ConversationFailed("No successor", cause=rejected)),), ())
        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED,
            message="Check the input.",
            service_context="Prediction did not run.",
            error=exhausted,
            capture=unavailable_capture,
            reporting=ReportingSettings(),
        )

        bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=outcome.reporting)

        text = bound.job_text(
            acknowledged,
            outcome_summary=outcome.message,
            primary_failure_explained=outcome.primary_failure_explained,
        )

        self.assertEqual(1, text.count("interpretation service rejected"))
        self.assertIn("Prediction did not run.", text)
        self.assertNotIn("Check the input.", text)
        self.assertIn("Diagnostic capture unavailable", text)
        self.assertTrue(outcome.error.omitted)
        self.assertIn(outcome.error.occurrence, text)
        self.assertNotIn("PRIVATE", text)

    def test_foreign_and_historical_model_claims_are_never_current_advice(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings.from_config({
            "logging": {"level": "INFO"},
            "diagnostics": {"operator": ["public"], "job": ["public", "input", "external"], "model": ["public"]},
        })

        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign = ModelReportedInterpretationProblem(model_summary="OTHER-JOB-QUOTE")
            foreign.__cause__ = ValueError("OTHER-JOB-PROVIDER-QUOTE")

        with sensitivity(Sensitivity.INPUT, independent=True):
            wrapper = DiagnosticError("Local input.")
            local = ModelReportedInterpretationProblem(model_summary="OLD-VISIT-QUOTE")
            earlier = replace(DiagnosticSnapshot.from_message("Earlier endpoint."), cause=snapshot(local))
            wrapper.__cause__ = foreign
            diagnostic = replace(snapshot(wrapper), children=(earlier,))

        bound = AttemptDiagnostic(acknowledged, diagnostic, reporting=reporting)
        text = bound.job_text(acknowledged, outcome_summary="Cannot interpret.")
        self.assertNotIn("QUOTE", text)
        self.assertEqual("Local input.", text.splitlines()[1])

    def test_direct_interpreter_admits_only_the_selected_quote_without_its_source_graph(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings.from_config({
            "logging": {"level": "INFO"},
            "diagnostics": {"operator": ["public"], "job": ["public", "input", "external"], "model": ["public"]},
        })

        with sensitivity(Sensitivity.INPUT, independent=True):
            earlier = ModelReportedInterpretationProblem(model_summary="PRIVATE-EARLIER")
            current = ModelReportedInterpretationProblem(model_summary="Specify a proton integral.")
            identifier = "PRIVATE-INPUT"
            current.__cause__ = DiagnosticError(t"{identifier=}")
            current.add_note("PRIVATE-EXTERNAL-NOTE")
            failure = InterpretationFailed(((1, earlier), (2, current)), ())

        wrapper = DiagnosticError("Another source.")
        wrapper.__cause__ = failure

        for error in (failure, wrapper):
            outcome = AnalysisFailure(
                code=FailureCode.INTERPRETER_FAILED, message="Check the input.", error=error, reporting=reporting,
            )
            bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
            text = bound.job_text(acknowledged, outcome_summary=outcome.message)
            self.assertEqual(error is failure, "Specify a proton integral." in text)
            structured = json.dumps(bound.job_diagnostic(acknowledged))
            self.assertNotIn("Specify a proton integral.", structured)
            self.assertNotIn("PRIVATE-", text + structured)

    def test_oversized_report_preserves_the_correction_and_redacts_before_clipping(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem
        from provider_core.validation.upstream.nmr.v1.attempt_request import MAX_OUTCOME_TEXT_CHARACTERS

        acknowledged = acknowledge_start(record(), admission())
        reporting = ReportingSettings.from_config({
            "logging": {"level": "INFO"},
            "diagnostics": {"operator": ["public"], "job": ["public", "input", "external"], "model": ["public"]},
        })
        hint = "Supply the missing proton integral."
        credential = "NEVER-EXPOSE-EVEN-THE-FIRST-HALF"
        claim = hint.ljust(MAX_OUTCOME_TEXT_CHARACTERS - 16, ".") + credential + "x" * 2049
        error = InterpretationFailed(((1, ModelReportedInterpretationProblem(model_summary=claim)),), ())
        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED, message="Check your input.", error=error,
            reporting=reporting, diagnostic_secrets=(credential,),
        )
        bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
        message = bound.job_text(acknowledged, outcome_summary=outcome.message)
        self.assertIn(hint, message)
        self.assertNotIn(hint, json.dumps(bound.job_diagnostic(acknowledged)))
        self.assertNotIn("NEVER-EXPOSE", message)
        self.assertNotIn(b"NEVER-EXPOSE", outcome.evidence.content)
        self.assertLessEqual(len(message), MAX_OUTCOME_TEXT_CHARACTERS)

    def test_job_explanation_precedes_old_failures_only_with_external_permission(self):
        from provider_core.interpreter import ModelReportedInterpretationProblem

        acknowledged = acknowledge_start(record(), admission())
        secret = "CREDENTIAL-PRIVATE-52abab"
        claim = "Specify the nucleus for each spectrum."
        report = ModelReportedInterpretationProblem(model_summary=claim + " " + secret)
        failure = InterpretationFailed(((1, ValueError("earlier " * 200)), (2, report)), ())

        for categories in (["public"], ["public", "input"], ["public", "external"], ["public", "input", "external"]):
            reporting = ReportingSettings.from_config({
                "logging": {"level": "INFO"},
                "diagnostics": {
                    "operator": ["public"], "job": categories, "model": ["public"],
                },
            })
            outcome = AnalysisFailure(
                code=FailureCode.INTERPRETER_FAILED,
                message="Check the request.",
                error=failure,
                reporting=reporting,
                diagnostic_secrets=(secret,),
            )
            bound = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
            message = bound.job_text(acknowledged, outcome_summary=outcome.message)
            self.assertEqual(("external" in categories) and ("input" in categories), claim in message)
            self.assertNotIn(secret, message)
            structured = json.dumps(bound.job_diagnostic(acknowledged))
            self.assertNotIn(claim, structured)
            self.assertNotIn(secret, structured)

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
        # The public correlation ID can contain the HTTP status by chance.
        diagnostic = replace(outcome.error, occurrence="503" + "0" * 29)
        bound = AttemptDiagnostic(acknowledged, diagnostic)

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

        public_details = public.removesuffix(f"\ndiagnostic_ref='{diagnostic.occurrence}'")
        operator_details = operator.partition("\n")[2]

        for useful in ("http_status", "503", "request:fixture"):
            self.assertIn(useful, operator_details)
            self.assertNotIn(useful, public_details)

        self.assertNotIn("PRIVATE", operator)
        self.assertNotIn(b"PRIVATE", outcome.evidence.content)
        self.assertEqual("ChatFailed", outcome.error.error_type)
        self.assertEqual((), outcome.error.children)

    def test_service_correction_reports_follow_configured_operator_categories(self):
        from provider_core.conversation_errors import ToolRejected
        from provider_core.diagnostics import failure_evidence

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

                report = failure_evidence(failure, secrets=(), reporting=reporting)
                correction = report["relationships"][0]["failure"]

                self.assertEqual(rejection.error.occurrence, correction["diagnostic_ref"])
                # The random diagnostic reference may itself contain the digits 127.
                self.assertEqual(include_input, "127" in correction["message"])

                if not include_input:
                    self.assertIn("[withheld]", correction["message"])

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
        self.assertIn("…", view)
        self.assertIn("expected_points=128", view)
        self.assertIn("got_points=127", view)


class InputDiagnosticCompositionTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_codec_failure_reaches_correction_and_terminal_views(self):
        from dataclasses import dataclass
        from typing import Annotated
        from pydantic import Field
        from provider_core.payload import JsonDataclassCodec, PayloadRejected
        from provider_core.interpreter_settings import InterpreterSettings
        from provider_core.validation.upstream.nmr.v1.job_input import verify_job_input
        from tests.fakes.conversation import call, endpoint, interpreter_test_limits
        from tests.fakes.job_input import facts, response

        @dataclass(frozen=True)
        class SelectedInput:
            n_samples: Annotated[int, Field(le=10)]

        raw = b'{"n_samples":1000}'
        verified = verify_job_input(response(raw), feed=facts(raw))
        acknowledged = acknowledge_start(replace(record(), input=verified.identity), admission())
        reporting = ReportingSettings()
        codec = JsonDataclassCodec(format="test.selected-input.v1", value_type=SelectedInput)

        try:
            codec.decode(verified.specification_bytes)
        except PayloadRejected as rejected:
            captured = rejected.retained_diagnostic()
        else:
            self.fail("The selected-input codec must reject the invalid bound")

        source = AttemptDiagnostic(acknowledged, captured, reporting=reporting)

        from copy import deepcopy
        from unittest.mock import AsyncMock

        model = endpoint("fixture", call("one", "read", {}), call("two", "read", {}))
        complete = model.complete
        requests = []

        async def record_completion(messages, tools, *, not_after):
            requests.append(deepcopy(messages))

            return await complete(messages, tools, not_after=not_after)

        model.complete = AsyncMock(side_effect=record_completion)

        settings = InterpreterSettings(
            (lambda **grant: model,),
            policy=interpreter_test_limits()
            | {
                "interpretation_budget_seconds": 5,
                "reject_combined_messages_and_tools_over_bytes": 4096,
                "end_model_visit_after_turns": 2,
                "end_model_visit_after_rejections": 2,
            },
            secrets=(),
        )

        conversation = settings.new_interpreter(reporting=reporting)

        async def read_selected(_name, _arguments, *, not_after):
            raise source.tool_rejection(acknowledged)

        try:
            with self.assertRaises(InterpretationFailed) as caught:
                await conversation.run(
                    [],
                    [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
                    read_selected,
                )
        finally:
            await conversation.retire()

        self.assertTrue(conversation.retirement_confirmed)
        feedback = next(item["content"] for item in requests[1] if item["role"] == "tool")

        self.assertIn("less than or equal to 10", feedback)
        self.assertTrue(caught.exception.correction_failures)

        for correction in caught.exception.correction_failures:
            self.assertEqual(captured.occurrence, correction[-1].occurrence)

        outcome = AnalysisFailure(
            code=FailureCode.INTERPRETER_FAILED,
            message="Cannot finish interpretation.",
            error=caught.exception,
            reporting=reporting,
            input_diagnostics=(source,),
        )

        terminal = AttemptDiagnostic(
            acknowledged,
            outcome.error,
            reporting=reporting,
            input_diagnostics=outcome.input_diagnostics
        )

        text = terminal.job_text(acknowledged, outcome_summary=outcome.message, maximum_characters=768)
        document = terminal.job_diagnostic(acknowledged)

        self.assertEqual("InterpretationFailed", document["nodes"][0]["error_type"])
        self.assertEqual(outcome.error.occurrence, document["nodes"][0]["occurrence"])

        for surface in (text, json.dumps(document)):
            self.assertIn("less than or equal to 10", surface)

        self.assertIn(captured.occurrence, json.dumps(document))
        self.assertIs(captured, source.failure_snapshot)
