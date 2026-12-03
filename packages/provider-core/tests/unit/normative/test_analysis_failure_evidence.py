"""Scientific evidence retention does not widen typed diagnostic publication."""

import json
import unittest
from unittest.mock import patch

from nmr_diagnostics import DiagnosticError

from provider_core.analysis import AnalysisFailure
from provider_core.attempt_record import MAX_EVIDENCE_BYTES, ProtectedEvidence, acknowledge_start
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings
from tests.fakes.attempt_store import admission, record
from tests.fakes.outcomes import FailureCode


class AnalysisFailureEvidenceTests(unittest.TestCase):
    def test_supplied_scientific_evidence_keeps_exact_object_and_full_capacity(self):
        retained_bytes = b"INDEPENDENT-SCIENTIFIC-EVIDENCE".ljust(MAX_EVIDENCE_BYTES, b"x")
        evidence = ProtectedEvidence("fixture.scientific_failure.v1", retained_bytes)
        reporting = ReportingSettings()
        outcome = AnalysisFailure(
            code=FailureCode.INVALID_INPUT,
            message="Supply observations.",
            error=DiagnosticError(t"Reviewed input rejection"),
            reporting=reporting,
            evidence=evidence,
        )
        self.assertIs(evidence, outcome.evidence)
        self.assertIs(retained_bytes, outcome.evidence.content)
        self.assertIs(reporting, outcome.reporting)
        self.assertEqual("DiagnosticError", outcome.error.error_type)

        acknowledged = acknowledge_start(record(), admission())
        diagnostic = AttemptDiagnostic(acknowledged, outcome.error, reporting=reporting)
        self.assertNotIn("INDEPENDENT-SCIENTIFIC-EVIDENCE", diagnostic.job_text(acknowledged, outcome_summary=outcome.message))
        self.assertNotIn("INDEPENDENT-SCIENTIFIC-EVIDENCE", json.dumps(diagnostic.job_diagnostic(acknowledged)))

    def test_omitted_evidence_keeps_the_admitted_diagnostic_bytes(self):
        from provider_core.diagnostic_reporting import admit_diagnostic

        with patch("provider_core.analysis.admit_diagnostic", wraps=admit_diagnostic) as capture:
            outcome = AnalysisFailure(
                code=FailureCode.INVALID_INPUT,
                message="Supply observations.",
                error=DiagnosticError(t"Reviewed rejection"),
                reporting=ReportingSettings(),
            )
        self.assertEqual(1, capture.call_count)
        self.assertIn(outcome.error.occurrence.encode("ascii"), outcome.evidence.content)

    def test_independent_evidence_rejects_unadmitted_type_before_diagnostic_capture(self):
        with patch("provider_core.analysis.admit_diagnostic", side_effect=AssertionError("capture preceded admission")) as capture:
            with self.assertRaises(TypeError):
                AnalysisFailure(
                    code=FailureCode.INVALID_INPUT,
                    message="Supply observations.",
                    error=ValueError("rejected"),
                    reporting=ReportingSettings(),
                    evidence=b"unadmitted bytes",
                )
        capture.assert_not_called()

    def test_oversized_scientific_evidence_refuses_without_truncation(self):
        with self.assertRaises(ValueError):
            ProtectedEvidence("fixture.scientific_failure.v1", b"x" * (MAX_EVIDENCE_BYTES + 1))
