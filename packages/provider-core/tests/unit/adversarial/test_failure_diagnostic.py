"""Private or inconsistent wire facts cannot enter retained terminal delivery."""

from copy import deepcopy
import json
import unittest

from nmr_diagnostics import DiagnosticError, Sensitivity, sensitivity

from provider_core.adapters.nmr.v1.attempt_request import fail_body
from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic
from provider_core.response_json import ResponseRejected
from provider_core.validation.upstream.nmr.v1.attempt_request import read_fail_body
from provider_core.validation.upstream.nmr.v1.failure_diagnostic import require_failure_diagnostic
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
        message = self.bound.job_text(self.acknowledged, outcome_summary="\U0001f600" * 1024, maximum_characters=768)
        document = deepcopy(self.document)
        while len(json.dumps(document, separators=(",", ":")).encode()) < 3500:
            document["nodes"][0]["message"].append("x" * 400)
        body = fail_body(self.acknowledged.admission.execution_attempt_ref, "x" * 128, message, failure_diagnostic=document)
        self.assertLessEqual(len(body), 16384)
        self.assertEqual(document, read_fail_body(body, execution_attempt_ref=self.acknowledged.admission.execution_attempt_ref)[2])
