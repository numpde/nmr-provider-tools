"""Private or inconsistent wire facts cannot enter retained terminal delivery."""

from copy import deepcopy
import json
import unittest

from nmr_diagnostics import DiagnosticError, Sensitivity, sensitivity, snapshot

from provider_core.adapters.nmr.v1.attempt_request import fail_body
from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings
from provider_core.response_json import ResponseRejected
from provider_core.validation.upstream.nmr.v1.attempt_request import read_fail_body
from provider_core.validation.upstream.nmr.v1.failure_diagnostic import canonical_diagnostic, require_failure_diagnostic
from tests.fakes.attempt_store import admission, record
from tests.fakes.outcomes import FailureCode


class FailureDiagnosticAdmissionTests(unittest.TestCase):
    def setUp(self):
        with sensitivity(Sensitivity.INPUT):
            expected_points = 8193
            self.outcome = AnalysisFailure(code=FailureCode.INPUT_REJECTED, message="Cannot decode spectrum", error=DiagnosticError(t"{expected_points=}"))
        self.acknowledged = acknowledge_start(record(), admission())
        self.bound = AttemptDiagnostic(self.acknowledged, self.outcome.error)
        self.document = self.bound.job_diagnostic(self.acknowledged)

    def test_private_and_foreign_origin_fields_are_refused_before_delivery(self):
        for changes in ({"category": "operator"}, {"category": "secret"}, {"origin": "f" * 32}, {"value": float("nan")}):
            document = deepcopy(self.document)
            document["nodes"][0]["message"][1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ResponseRejected):
                require_failure_diagnostic(document)

    def test_joined_sources_roundtrip_without_sibling_origin_authority(self):
        reporting = ReportingSettings()
        first = self.outcome.error
        with sensitivity(Sensitivity.INPUT, independent=True):
            member_count = 2
            second = snapshot(DiagnosticError(t"{member_count=}"))
        branches = tuple(AttemptDiagnostic(self.acknowledged, original, reporting=reporting) for original in (first, second))
        primary = snapshot(DiagnosticError(t"Cannot read the selected inputs."))
        bound = AttemptDiagnostic(self.acknowledged, primary, reporting=reporting, input_diagnostics=branches)
        document = bound.job_diagnostic(self.acknowledged)
        require_failure_diagnostic(document)
        self.assertLessEqual(len(canonical_diagnostic(document)), 4096)
        self.assertEqual(primary.occurrence, document["nodes"][0]["occurrence"])
        origins = {part["origin"] for node in document["nodes"] for part in node["message"] if type(part) is dict and part.get("category") == "input"}
        self.assertEqual({first.origin, second.origin}, origins)
        message = bound.job_text(self.acknowledged, outcome_summary="Cannot read the selected inputs.")
        body = fail_body(self.acknowledged.admission.execution_attempt_ref, "input_rejected", message, failure_diagnostic=document)
        self.assertEqual(document, read_fail_body(body, execution_attempt_ref=self.acknowledged.admission.execution_attempt_ref)[2])
        altered = deepcopy(document)
        source_node = next(node for node in altered["nodes"] if node["origin"] == first.origin)
        field = next(part for part in source_node["message"] if type(part) is dict and part.get("category") == "input")
        field["origin"] = second.origin
        with self.assertRaises(ResponseRejected):
            require_failure_diagnostic(altered)

    def test_input_origin_may_match_an_ancestor_but_not_an_unrelated_source(self):
        document = deepcopy(self.document)
        child = deepcopy(document["nodes"][0])
        child.update(occurrence="c" * 32, origin="d" * 32, cause=2)
        nested = deepcopy(child)
        nested.update(occurrence="e" * 32, origin="f" * 32, cause=None)
        document["nodes"][0]["children"] = [1]
        document["nodes"].extend((child, nested))
        for origin in (document["nodes"][0]["origin"], child["origin"], nested["origin"]):
            nested["message"][1]["origin"] = origin
            require_failure_diagnostic(document)
        nested["message"][1]["origin"] = "1" * 32
        with self.assertRaises(ResponseRejected):
            require_failure_diagnostic(document)

    def test_cycles_disconnected_nodes_and_ambiguous_identifiers_are_refused(self):
        for mutation in ("cycle", "disconnected", "newline", "false_root"):
            document = deepcopy(self.document)
            if mutation == "cycle":
                document["nodes"][0]["cause"] = 0
            elif mutation == "disconnected":
                document["nodes"].append(deepcopy(document["nodes"][0]))
            elif mutation == "newline":
                document["nodes"][0]["occurrence"] += "\n"
            else:
                document["root"] = False
            with self.subTest(mutation=mutation), self.assertRaises(ResponseRejected):
                require_failure_diagnostic(document)

    def test_worst_unicode_message_plus_full_graph_fits_actual_request_limit(self):
        document = deepcopy(self.document)
        parts = document["nodes"][0]["message"]
        while len(canonical_diagnostic(document)) < 3584:
            parts.append("x" * 400)
        parts.append("x" * (4096 - len(canonical_diagnostic(document)) - 3))
        self.assertEqual(4096, len(canonical_diagnostic(document)))
        reference = self.acknowledged.admission.execution_attempt_ref
        for character in ("\U0001f600", "\x01"):
            message = character * 1024
            body = fail_body(reference, "x" * 128, message, failure_diagnostic=document)
            self.assertLessEqual(len(body), 16384)
            self.assertEqual(("x" * 128, message, document), read_fail_body(body, execution_attempt_ref=reference))
