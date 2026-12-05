"""Private transport preserves evidence without creating disclosure authority."""

from dataclasses import replace
import json
import math
import unittest

from nmr_diagnostics import (
    DiagnosticCodec,
    DiagnosticError,
    DiagnosticSnapshot,
    Sensitive,
    Sensitivity,
    render,
    project,
    sensitivity,
    snapshot,
)

from nmr_diagnostics.core import _Field, _Message, _Value
from nmr_diagnostics.codec import MAX_DIAGNOSTIC_BYTES


class DiagnosticCodecTests(unittest.TestCase):
    def setUp(self):
        self.codec = DiagnosticCodec()

    def captured(self):
        with sensitivity(Sensitivity.INPUT):
            expected_points = 8193
            got_points = 8192
            location = Sensitive("OPERATOR-CANARY", Sensitivity.OPERATOR)
            secret = Sensitive("SECRET-CANARY", Sensitivity.SECRET)
            failure = DiagnosticError(t"{expected_points=} but {got_points=}; {location=}; {secret=}")

        return snapshot(failure)

    def test_literal_capture_reserves_marker_space_within_its_codec_bound(self) -> None:
        for message_character in ("x", "λ"):
            for message_characters in (8191, 8192, 8193):
                for producer_kind in ("exception", "observation"):
                    with self.subTest(
                        message_character=message_character,
                        message_characters=message_characters,
                        producer_kind=producer_kind,
                    ):
                        literal_message = message_character * message_characters

                        captured_diagnostic = (
                            snapshot(DiagnosticError(literal_message))
                            if producer_kind == "exception"
                            else DiagnosticSnapshot.from_message(literal_message)
                        )

                        expected_message = (
                            literal_message if message_characters <= 8192 else literal_message[:8181] + "[truncated]"
                        )

                        encoded_diagnostic = self.codec.encode(captured_diagnostic)
                        decoded_diagnostic = self.codec.decode(encoded_diagnostic)

                        self.assertEqual(captured_diagnostic.occurrence, decoded_diagnostic.occurrence)
                        self.assertEqual(encoded_diagnostic, self.codec.encode(decoded_diagnostic))
                        self.assertEqual(expected_message, render(decoded_diagnostic).removeprefix("DiagnosticError: "))
                        redacted_diagnostic = captured_diagnostic.redacted(lambda literal_text: literal_text)

                        self.assertEqual(
                            expected_message,
                            render(redacted_diagnostic).removeprefix("DiagnosticError: ")
                        )

                        self.codec.encode(redacted_diagnostic)

                        public_projection = project(
                            decoded_diagnostic,
                            allowed=frozenset({Sensitivity.PUBLIC}),
                            origins=frozenset()
                        )

                        self.assertTrue(public_projection["nodes"][0]["omitted"])

    def test_note_capture_marks_reduction_without_changing_external_classification(self) -> None:
        for note_count in (8, 9):
            with self.subTest(note_count=note_count):
                noted_failure = ValueError("original external cause")

                for note_index in range(note_count):
                    noted_failure.add_note(f"external-note-{note_index}")

                captured_diagnostic = snapshot(noted_failure)
                decoded_diagnostic = self.codec.decode(self.codec.encode(captured_diagnostic))

                self.assertEqual(8, len(decoded_diagnostic.notes))
                self.assertEqual(note_count > 8, captured_diagnostic.omitted)
                self.assertEqual(note_count > 8, decoded_diagnostic.omitted)
                external_view = render(decoded_diagnostic, allowed=frozenset({Sensitivity.EXTERNAL}))
                public_view = render(decoded_diagnostic)

                for note_index in range(8):
                    self.assertIn(f"external-note-{note_index}", external_view)
                    self.assertNotIn(f"external-note-{note_index}", public_view)

                self.assertNotIn("external-note-8", external_view)
                self.assertEqual(note_count > 8, "[evidence omitted]" in external_view)

                # This public view omits native notes independently of capture.
                public_projection = project(
                    decoded_diagnostic,
                    allowed=frozenset({Sensitivity.PUBLIC}),
                    origins=frozenset()
                )

                self.assertTrue(public_projection["nodes"][0]["omitted"])
                self.assertEqual(decoded_diagnostic.occurrence, public_projection["nodes"][0]["occurrence"])
                self.assertNotIn("external-note", str(public_projection))

    def test_roundtrip_preserves_identity_classification_and_authorized_facts(self):
        original = self.captured()
        encoded = self.codec.encode(original)
        decoded = self.codec.decode(encoded)

        self.assertEqual(original.occurrence, decoded.occurrence)
        self.assertEqual(encoded, self.codec.encode(decoded))
        source_view = render(decoded, allowed=frozenset({Sensitivity.INPUT}))

        self.assertIn("8193", source_view)
        self.assertIn("8192", source_view)
        self.assertNotIn("OPERATOR-CANARY", source_view)
        self.assertIn("OPERATOR-CANARY", render(decoded, allowed=frozenset({Sensitivity.OPERATOR})))
        self.assertNotIn(b"SECRET-CANARY", encoded)
        self.assertNotIn("SECRET-CANARY", render(decoded, allowed=frozenset(Sensitivity)))
        self.assertNotIn("8193", render(decoded))

    def test_observation_roundtrip_does_not_invent_a_failure(self):
        with sensitivity(Sensitivity.INPUT):
            candidate_count = 3
            captured = DiagnosticSnapshot.from_message(t"{candidate_count=}")

        decoded = self.codec.decode(self.codec.encode(captured))

        self.assertIsNone(decoded.error_type)
        self.assertIsNone(decoded.cause)
        self.assertEqual(captured.occurrence, decoded.occurrence)

        self.assertEqual(
            "candidate_count=3",  # machine-string: Assert the exact observation projection without an invented exception prefix.
            render(decoded, allowed=frozenset({Sensitivity.INPUT})),
        )

    def test_foreign_cause_stays_external_after_roundtrip(self):
        try:
            try:
                raise ValueError("FOREIGN-CANARY")
            except ValueError as cause:
                raise DiagnosticError("Cannot decode spectrum") from cause
        except DiagnosticError as failure:
            original = snapshot(failure)

        decoded = self.codec.decode(self.codec.encode(original))

        self.assertIn("Caused by ValueError", render(decoded))
        self.assertNotIn("FOREIGN-CANARY", render(decoded, allowed=frozenset({Sensitivity.INPUT})))
        self.assertIn("FOREIGN-CANARY", render(decoded, allowed=frozenset({Sensitivity.EXTERNAL})))
        self.assertTrue(decoded.locations)
        self.assertTrue(decoded.cause.locations)
        self.assertEqual(original.cause.locations[-1].line.scalar, decoded.cause.locations[-1].line.scalar)
        self.assertNotIn(__file__, render(decoded, allowed=frozenset({Sensitivity.INPUT})))
        self.assertIn(__file__, render(decoded, allowed=frozenset({Sensitivity.OPERATOR})))

    def test_call_site_cannot_be_downgraded_on_wire(self):
        try:
            raise DiagnosticError("Cannot decode")
        except DiagnosticError as failure:
            encoded = self.codec.encode(snapshot(failure))

        document = json.loads(encoded)
        document["diagnostic"]["locations"][0]["file"]["levels"] = ["PUBLIC"]

        with self.assertRaises(ValueError):
            self.codec.decode(json.dumps(document).encode())

        for scalar in (True, 0, -1, 2**40, "12"):
            document = json.loads(encoded)
            document["diagnostic"]["locations"][0]["line"]["scalar"] = scalar

            with self.subTest(scalar=scalar), self.assertRaises(ValueError):
                self.codec.decode(json.dumps(document).encode())

    def test_nonfinite_scientific_facts_use_explicit_json_tags(self):
        for number in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(number=number):
                with sensitivity(Sensitivity.INPUT):
                    failure = DiagnosticError(t"{number=}")

                encoded = self.codec.encode(snapshot(failure))
                document = json.loads(encoded)

                self.assertIn("nonfinite", document["diagnostic"]["message"][1]["value"]["scalar"])
                decoded = self.codec.decode(encoded)
                scalar = decoded._message.parts[1].value.scalar

                self.assertTrue(math.isnan(scalar) if math.isnan(number) else scalar == number)

    def test_schema_drift_unknown_labels_and_plaintext_secrets_are_rejected(self):
        original = json.loads(self.codec.encode(self.captured()))

        for change in ("extra", "revision", "unknown-label", "empty-labels", "secret", "wrong-bool"):
            document = json.loads(json.dumps(original))
            diagnostic = document["diagnostic"]
            field = diagnostic["message"][1]["value"]

            if change == "extra":
                diagnostic["surprise"] = True
            elif change == "revision":
                document["format"] = "unrecognized.v99"
            elif change == "unknown-label":
                field["levels"] = ["UNRECOGNIZED"]
            elif change == "empty-labels":
                field["levels"] = []
            elif change == "secret":
                field["levels"] = ["SECRET"]
            else:
                diagnostic["omitted"] = 1

            with self.subTest(change=change), self.assertRaises(ValueError):
                self.codec.decode(json.dumps(document).encode())

    def test_duplicate_fields_and_noncanonical_nonfinite_numbers_are_rejected(self):
        for payload in (
            b'{"format":"nmr.diagnostic.v1","format":"other","diagnostic":{}}',
            b'{"format":"nmr.diagnostic.v1","diagnostic":NaN}',
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.codec.decode(payload)

        encoded = self.codec.encode(self.captured())

        for overflow in (b"1e9999", b"-1e9999"):
            payload = encoded.replace(b'"scalar":8193', b'"scalar":' + overflow, 1)

            self.assertNotEqual(encoded, payload)

            with self.subTest(overflow=overflow), self.assertRaises(ValueError):
                self.codec.decode(payload)

    def test_oversized_and_deep_graphs_fail_admission(self):
        with self.assertRaises(ValueError):
            self.codec.decode(b" " * (MAX_DIAGNOSTIC_BYTES + 1))

        captured = self.captured()

        for _ in range(9):
            captured = replace(captured, cause=captured)

        with self.assertRaises(ValueError):
            self.codec.encode(captured)

    def test_group_and_omission_markers_survive_roundtrip(self):
        first = DiagnosticError("First failure")
        second = DiagnosticError("Cleanup failure")
        group = ExceptionGroup("Independent failures", [first, second])
        captured = snapshot(group)
        decoded = self.codec.decode(self.codec.encode(captured))

        self.assertEqual(
            [
                child.occurrence
                for child in captured.children
            ],
            [
                child.occurrence
                for child in decoded.children
            ]
        )

        self.assertIn("Cleanup failure", render(decoded))
        omitted = replace(captured, omitted=True)

        self.assertIn("evidence omitted", render(self.codec.decode(self.codec.encode(omitted))))

    def test_encoder_rejects_unreviewed_objects_before_custom_attribute_access(self):
        class Unsafe:
            def __getattr__(self, name):
                raise AssertionError("Encoder must not inspect arbitrary object attributes")

        captured = replace(self.captured(), _message=_Message((Unsafe(),)))

        with self.assertRaises(ValueError):
            self.codec.encode(captured)

        captured = replace(
            self.captured(),
            _message=_Message((_Field(_Value(frozenset({Sensitivity.INPUT}), scalar=Unsafe()), None, ""),)),
        )

        with self.assertRaises(ValueError):
            self.codec.encode(captured)

    def test_long_external_scalar_is_omitted_whole_before_later_redaction(self):
        external_text = "a" * 2040 + "SYNTHETIC-CREDENTIAL-CANARY"
        captured = snapshot(ValueError(external_text))
        encoded = self.codec.encode(captured)

        self.assertNotIn(b"SYNTHETIC", encoded)
        self.assertNotIn(b"a" * 100, encoded)

        self.assertIn(
            "string capture bound",
            render(self.codec.decode(encoded), allowed=frozenset({Sensitivity.EXTERNAL}))
        )

    def test_dynamic_format_spec_cannot_smuggle_private_text_into_bytes(self):
        width = "SYNTHETIC-PRIVATE-FORMAT-CANARY"
        number = 3
        captured = snapshot(DiagnosticError(t"{number=:{width}}"))
        encoded = self.codec.encode(captured)

        self.assertNotIn(width.encode(), encoded)
        self.assertIn("format spec", render(self.codec.decode(encoded), allowed=frozenset({Sensitivity.EXTERNAL})))


if __name__ == "__main__":
    unittest.main()
