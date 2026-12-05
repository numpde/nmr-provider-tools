"""The installed SDK retains valid bounded evidence from its diagnostic producer."""

import unittest

from nmr_diagnostics import DiagnosticCodec, DiagnosticError, render, snapshot
from provider_core.diagnostic_reporting import ReportingSettings, admit_diagnostic


class DiagnosticCaptureLimitsTests(unittest.TestCase):
    def test_oversized_literal_keeps_its_useful_prefix_after_sdk_admission(self) -> None:
        reporting = ReportingSettings()
        operation_prefix = "Cannot decode the selected spectrum. "
        reported_failure = DiagnosticError(operation_prefix + "x" * 8193)
        original_snapshot = snapshot(reported_failure)
        (admitted_snapshot, protected_evidence) = admit_diagnostic(reported_failure, reporting=reporting)
        decoded_snapshot = DiagnosticCodec().decode(protected_evidence.content)

        for (surface_name, retained_snapshot) in (("admitted", admitted_snapshot), ("encoded", decoded_snapshot)):
            with self.subTest(surface=surface_name):
                self.assertEqual(original_snapshot.occurrence, retained_snapshot.occurrence)
                self.assertEqual("DiagnosticError", retained_snapshot.error_type)
                projected_text = render(retained_snapshot).removeprefix("DiagnosticError: ")

                self.assertTrue(projected_text.startswith(operation_prefix))
                self.assertTrue(projected_text.endswith("[truncated]"))
                self.assertEqual(8192, len(projected_text))
                self.assertNotIn("omitted by admission bound", projected_text)
                self.assertNotIn("capture unavailable", projected_text.lower())

    def test_note_reduction_flag_survives_sdk_redaction_and_encoding(self) -> None:
        for note_count in (8, 9):
            with self.subTest(note_count=note_count):
                reported_failure = ValueError("external cause")

                for note_index in range(note_count):
                    reported_failure.add_note(f"external-note-{note_index}")

                (admitted_snapshot, protected_evidence) = admit_diagnostic(
                    reported_failure,
                    reporting=ReportingSettings()
                )

                decoded_snapshot = DiagnosticCodec().decode(protected_evidence.content)

                self.assertEqual(note_count > 8, admitted_snapshot.omitted)
                self.assertEqual(note_count > 8, decoded_snapshot.omitted)
                self.assertNotIn(b"external-note-", protected_evidence.content)
