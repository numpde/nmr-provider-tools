"""Verify the private scientific process channel transports only portable records."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
import socket
import traceback
import unittest
from unittest.mock import patch

from provider_core.contribution import CallRef
from provider_core.contribution_errors import CallRejected, ScientificRejection

from provider_core.hosting import (
    AcceptanceState,
    DispatchState,
    Failure,
    Invocation,
    Observation,
    OperationPolicy,
    OperationRef,
    Outcome,
    ReservationRef,
    ResourceState,
    ResultState,
    StartDeadlineExpired,
)

from provider_core.process_wire import (
    MAX_DIAGNOSTIC_CHARACTERS,
    MAX_EXCEPTION_NOTES,
    MAX_FAILURE_NOTE_CHARACTERS,
    MAX_FAILURE_DEPTH,
    MAX_FAILURE_NODES,
    MAX_FRAME_BYTES,
    MAX_PAYLOAD_BYTES,
    MAX_TRACEBACK_FRAMES,
    MAX_TRACEBACK_LINE,
    MAX_TRACEBACK_LOCATION_CHARACTERS,
    RemoteScienceError,
    decode_frame,
    decoded_error_evidence,
    frame,
    receive,
)


def roundtrip(sdk_value):
    return decode_frame(frame(sdk_value)[4:])


class ProcessWireTests(unittest.TestCase):
    def test_ordinary_values_and_unclassified_failures_do_not_load_reporting(self):
        from provider_core.diagnostic_reporting import ReportingSettings

        with patch.object(ReportingSettings, "load", side_effect=OSError("unreadable reporting source")) as load:
            encoded = frame({"values": [None, True, 12, 1.5, "text", b"bytes", ("tuple",)], "failure": RuntimeError("ordinary")})
            received = decode_frame(encoded[4:])

        load.assert_not_called()
        self.assertEqual([None, True, 12, 1.5, "text", b"bytes", ("tuple",)], received["values"])
        self.assertIs(type(received["failure"]), RuntimeError)

    def test_classified_siblings_and_causes_share_one_loaded_reporting_snapshot(self):
        from nmr_diagnostics import DiagnosticError
        from provider_core.diagnostic_reporting import ReportingSettings, admit_diagnostic

        selected_reporting = ReportingSettings(logging_level_name="DEBUG")
        first_failure = DiagnosticError(t"First classified failure")
        second_failure = DiagnosticError(t"Second classified failure")
        causal_failure = RuntimeError("outer")
        causal_failure.__cause__ = DiagnosticError(t"Classified cause")

        with patch.object(ReportingSettings, "load", side_effect=[selected_reporting, AssertionError("policy reloaded")]) as load:
            with patch("provider_core.diagnostic_reporting.admit_diagnostic", wraps=admit_diagnostic) as capture:
                frame([first_failure, {"failure": second_failure}, causal_failure])

        load.assert_called_once_with()
        self.assertEqual(3, capture.call_count)
        for captured in capture.call_args_list:
            self.assertIs(selected_reporting, captured.kwargs["reporting"])

    def test_explicit_reporting_snapshot_is_not_loaded_or_replaced(self):
        from nmr_diagnostics import DiagnosticError
        from provider_core.diagnostic_reporting import ReportingSettings, admit_diagnostic

        selected_reporting = ReportingSettings(logging_level_name="WARNING")

        with patch.object(ReportingSettings, "load", side_effect=OSError("source became unreadable")) as load:
            with patch("provider_core.diagnostic_reporting.admit_diagnostic", wraps=admit_diagnostic) as capture:
                frame([DiagnosticError(t"First"), DiagnosticError(t"Second")], reporting=selected_reporting)

        load.assert_not_called()
        self.assertEqual(2, capture.call_count)
        for captured in capture.call_args_list:
            self.assertIs(selected_reporting, captured.kwargs["reporting"])

    def test_required_reporting_source_failure_propagates_without_default_capture(self):
        from nmr_diagnostics import DiagnosticError
        from provider_core.diagnostic_reporting import ReportingSettings

        original_failure = OSError("reporting source failed")
        with patch.object(ReportingSettings, "load", side_effect=original_failure) as load:
            with self.assertRaises(OSError) as failed:
                frame(["ordinary first", DiagnosticError(t"Capture requires policy")])

        self.assertIs(original_failure, failed.exception)
        load.assert_called_once_with()

    def test_classified_failure_keeps_occurrence_facts_and_never_duplicates_foreign_prose(self):
        from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, render, sensitivity, snapshot
        from provider_core.diagnostic_reporting import admit_diagnostic

        class SpectrumRejected(DiagnosticError, ValueError):
            pass

        with sensitivity(Sensitivity.INPUT, independent=True):
            (expected_points, got_points) = (128, 127)
            location = Sensitive("/private/operator/source", Sensitivity.OPERATOR)
            secret = Sensitive("WIRE-SECRET-CANARY", Sensitivity.SECRET)

            try:
                raise OSError(5, "WIRE-FOREIGN-PROSE-CANARY")
            except OSError as cause:
                try:
                    raise SpectrumRejected(t"{expected_points=} but {got_points=}; {location=}; {secret=}") from cause
                except SpectrumRejected as failure:
                    original = snapshot(failure)
                    encoded = frame(failure)

        self.assertNotIn(b"WIRE-SECRET-CANARY", encoded)
        self.assertNotIn(b"WIRE-FOREIGN-PROSE-CANARY", encoded)
        received = decode_frame(encoded[4:])

        self.assertIs(type(received), ValueError)
        self.assertIs(type(received.__cause__), OSError)
        retained = decoded_error_evidence(received).diagnostic

        self.assertEqual(original.occurrence, retained.occurrence)
        self.assertEqual(original.origin, retained.origin)
        self.assertTrue(retained.locations)
        (admitted, _) = admit_diagnostic(received)

        self.assertEqual(original.occurrence, admitted.occurrence)
        operator = render(admitted, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.OPERATOR}))

        self.assertIn("/private/operator/source", operator)
        self.assertNotIn("expected_points=128", operator)

        scientific = render(
            admitted,
            allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}),
            origins=frozenset({admitted.origin})
        )

        self.assertIn("expected_points=128", scientific)
        self.assertIn("got_points=127", scientific)
        (forwarded, _) = admit_diagnostic(roundtrip(received))

        self.assertEqual(original.occurrence, forwarded.occurrence)
        self.assertEqual(retained.locations, forwarded.locations)
        from provider_core.conversation_errors import ToolRejected

        rejection = ToolRejected(received)

        self.assertEqual(frozenset(), rejection.input_origins)

        self.assertNotIn(
            "expected_points=128",
            render(
                rejection.error,
                allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}),
                origins=rejection.input_origins,
            ),
        )

    def test_nested_classified_builtin_families_and_control_codes_survive(self):
        from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, snapshot
        from provider_core.diagnostic_reporting import admit_diagnostic

        class MissingReceipt(DiagnosticError, FileNotFoundError):
            pass

        class StartupRefused(DiagnosticError, RuntimeError):
            pass

        location = Sensitive("/operator/missing-receipt", Sensitivity.OPERATOR)

        try:
            raise MissingReceipt(t"Cannot open {location=}.")
        except MissingReceipt as original:
            inner_ref = snapshot(original).occurrence

            try:
                raise StartupRefused("Cannot initialize the scientific worker.") from original
            except StartupRefused as outer:
                outer_ref = snapshot(outer).occurrence

                received = roundtrip(
                    ExceptionGroup(
                        "independent control outcomes",
                        [
                            outer,
                            CallRejected(code="select_source", message="Select a source."),
                            StartDeadlineExpired("Admission expired."),
                        ],
                    )
                )

        self.assertIs(type(received.exceptions[0]), RuntimeError)
        self.assertIs(type(received.exceptions[0].__cause__), FileNotFoundError)
        (captured, _) = admit_diagnostic(received.exceptions[0])
        (inner, _) = admit_diagnostic(received.exceptions[0].__cause__)

        self.assertEqual(outer_ref, captured.occurrence)
        self.assertEqual(inner_ref, inner.occurrence)
        self.assertIs(type(received.exceptions[1]), CallRejected)
        self.assertEqual("select_source", received.exceptions[1].code)
        self.assertIs(type(received.exceptions[2]), StartDeadlineExpired)

    def test_classified_wire_payload_refuses_malformed_oversized_and_conflicting_snapshots(self):
        from nmr_diagnostics import DiagnosticError

        try:
            raise DiagnosticError("Inner condition.")
        except DiagnosticError as cause:
            try:
                raise DiagnosticError("Outer condition.") from cause
            except DiagnosticError as error:
                original = json.loads(frame(error)[4:])

        for invalid in (12, "{}", "x" * (MAX_PAYLOAD_BYTES + 1)):
            with self.subTest(invalid_type=type(invalid)):
                damaged = dict(original, diagnostic=invalid)

                with self.assertRaises(ValueError):
                    decode_frame(json.dumps(damaged).encode())

        original["cause"]["diagnostic"] = original["diagnostic"]

        with self.assertRaises(ValueError):
            decode_frame(json.dumps(original).encode())

    def test_private_notes_survive_wire_with_causes_and_independent_cleanup(self):
        cause = ValueError("geometry did not converge")
        failed = RuntimeError("later geometry failed")
        failed.__cause__ = cause

        failed.add_note(
            'failed_geometry=2; completed_request_sha256=["abc123"]; artifact_id=report-1; token=private-token'
        )

        cleanup = OSError("cleanup failed")
        received = decode_frame(frame(ExceptionGroup("work and cleanup", [failed, cleanup]))[4:])
        evidence = decoded_error_evidence(received.exceptions[0])

        self.assertEqual(first="builtins.RuntimeError", second=evidence.original_type)
        self.assertEqual(first="builtins.ValueError", second=evidence.cause.original_type)
        self.assertIn(member="completed_request_sha256", container=evidence.notes[0])
        forwarded = decode_frame(frame(received)[4:])

        self.assertEqual(first=evidence.notes, second=decoded_error_evidence(forwarded.exceptions[0]).notes)
        self.assertFalse(expr=evidence.notes_omitted)
        self.assertEqual(first=2, second=len(received.exceptions))

    def test_aggregate_note_budget_keeps_failure_frame_encodable(self):
        failures = [RuntimeError("scientific failure") for _ in range(MAX_FAILURE_NODES - 1)]

        for failure in failures:
            for _ in range(MAX_EXCEPTION_NOTES):
                failure.add_note("\U00010400" * MAX_DIAGNOSTIC_CHARACTERS)

        encoded = frame(ExceptionGroup("independent failures", failures))

        self.assertLessEqual(a=len(encoded) - 4, b=MAX_FRAME_BYTES)
        decoded = decode_frame(encoded[4:])
        notes = [decoded_error_evidence(failure) for failure in decoded.exceptions]

        self.assertLessEqual(
            a=sum(
                len(note)
                for evidence in notes
                for note in evidence.notes
            ),
            b=MAX_FAILURE_NOTE_CHARACTERS
        )

        self.assertTrue(expr=any(evidence.notes_omitted for evidence in notes))
        self.assertEqual(first=len(failures), second=len(decoded.exceptions))

    def test_note_limits_mark_omission_without_retaining_secret_prefixes(self):
        failed = ValueError("calculation failed")

        failed.add_note("secret-prefix" + "x" * MAX_DIAGNOSTIC_CHARACTERS)

        for index in range(MAX_EXCEPTION_NOTES + 2):
            failed.add_note(f"completed index={index}")

        received = decode_frame(frame(failed)[4:])
        evidence = decoded_error_evidence(received)

        self.assertTrue(expr=evidence.notes_omitted)
        self.assertLessEqual(a=len(evidence.notes), b=MAX_EXCEPTION_NOTES)
        self.assertNotIn(member="secret-prefix", container="".join(evidence.notes))

    def test_foreign_enum_and_record_names_do_not_grant_wire_admission(self):
        # Identical names and fields do not grant access to the SDK wire registry
        @dataclass(frozen=True, slots=True)
        class CallRef:
            binding_id: str  # repo-check: allow-identifier-type -- Adversarial record mimics CallRef; decoding must reject the foreign record type.
            binding_revision: str
            name: str

        @dataclass(frozen=True, slots=True)
        class UnregisteredRecord:
            measurement: int

        foreign_outcome = Enum("Outcome", {"SUCCEEDED": Outcome.SUCCEEDED.value}, module="provider_fixture")

        unregistered_outcome = Enum(
            "UnregisteredOutcome",
            {"SUCCEEDED": Outcome.SUCCEEDED.value},
            module="provider_fixture"
        )

        for wire_candidate in [
            foreign_outcome.SUCCEEDED,
            unregistered_outcome.SUCCEEDED,
            CallRef("binding", "sha256:" + ("a" * 64), "calculate"),
            UnregisteredRecord(1),
        ]:
            with self.subTest(wire_type=type(wire_candidate)), self.assertRaises(expected_exception=TypeError):
                frame(wire_candidate)

    def test_retry_permission_survives_foreign_exception_reconstruction(self):
        class ModelCallFailed(Exception):
            pass

        for retryable in (False, True):
            with self.subTest(retryable=retryable):
                received = roundtrip(Failure("calculation", ModelCallFailed("Model call failed"), retryable=retryable))

                self.assertIs(expr1=type(received.cause), expr2=RemoteScienceError)
                self.assertIs(expr1=received.retryable, expr2=retryable)
                self.assertEqual(first=received.phase, second="calculation")

        with self.assertRaises(expected_exception=TypeError):
            Failure("calculation", ModelCallFailed(), retryable="yes")

    def test_invocation_preserves_bytes_identity_and_policy(self):
        reservation = ReservationRef("host", "analysis", "allocation", "binding", "sha256:" + ("a" * 64))
        policy = OperationPolicy(5, 5, 5, 1000, 1000)

        invocation = Invocation(
            operation_id="operation",
            target=CallRef(reservation.binding_id, reservation.binding_revision, "prepare"),
            payload=b"\x00\xff\x01",
            states={},
            reservation=reservation,
            policy=policy,
        )

        self.assertEqual(first=invocation, second=roundtrip(invocation))

    def test_scientific_rejection_retains_the_correctable_outcome(self):
        operation = OperationRef("host", "analysis", "operation")

        observation = Observation(
            operation=operation,
            target=CallRef("binding", "sha256:" + ("a" * 64), "prepare"),
            revision=1,
            acceptance=AcceptanceState.OWNED,
            dispatch=DispatchState.STARTED,
            finished=True,
            outcome=Outcome.REJECTED,
            result_state=ResultState.NONE,
            result=None,
            states=(),
            progress=(),
            progress_dropped=0,
            failures=(Failure("calculation", ScientificRejection(code="missing_science", message="Supply formula")),),
            stop_requested=False,
            allowance_expired=False,
            resources=ResourceState.RELEASED,
        )

        received = roundtrip(observation)

        self.assertIs(expr1=Outcome.REJECTED, expr2=received.outcome)
        self.assertEqual(first="calculation", second=received.failures[0].phase)
        self.assertIsInstance(obj=received.failures[0].cause, cls=CallRejected)
        self.assertEqual(first="missing_science", second=received.failures[0].cause.code)

    def test_custom_scientific_rejection_keeps_correction_permission(self):
        class ProviderRejection(CallRejected):
            pass

        reconstructed = roundtrip(ProviderRejection(code="invalid_spectrum", message="Bad spectrum"))

        self.assertIs(expr1=CallRejected, expr2=type(reconstructed))
        self.assertEqual(first="invalid_spectrum", second=reconstructed.code)
        self.assertEqual(first="Bad spectrum", second=reconstructed.message)

    def test_foreign_failure_is_not_turned_into_input_rejection(self):
        reconstructed = roundtrip(LookupError("Lost scientific worker"))

        self.assertIsInstance(obj=reconstructed, cls=RemoteScienceError)
        self.assertNotIsInstance(obj=reconstructed, cls=CallRejected)

    def test_custom_error_rendering_cannot_erase_failure_evidence(self):
        class EmptyRejection(CallRejected):
            def __str__(self):
                return ""

        class BrokenRejection(CallRejected):
            def __str__(self):
                raise ValueError("Cannot render rejection")

        class BrokenForeignError(Exception):
            def __str__(self):
                raise ValueError("Cannot render failure")

        for rejection_type in (EmptyRejection, BrokenRejection):
            with self.subTest(rejection_type=rejection_type):
                received = roundtrip(rejection_type(code="bad_spectrum", message="Supply proton peaks"))

                self.assertIs(expr1=CallRejected, expr2=type(received))
                self.assertEqual(first="bad_spectrum", second=received.code)
                self.assertEqual(first="Supply proton peaks", second=received.message)

        failure = BrokenForeignError()
        failure.__cause__ = OSError("Checkpoint unavailable")
        received = roundtrip(failure)

        self.assertIs(expr1=RemoteScienceError, expr2=type(received))

        expected_type_name = f"{BrokenForeignError.__module__}.{BrokenForeignError.__qualname__}"  # machine-string: The reconstructed remote_type must equal the wire's dotted Python type identity

        self.assertEqual(first=expected_type_name, second=received.remote_type)
        self.assertIn(member="Failure text unavailable", container=str(received))
        self.assertIs(expr1=OSError, expr2=type(received.__cause__))
        self.assertEqual(first="Checkpoint unavailable", second=str(received.__cause__))

    def test_foreign_exception_names_do_not_grant_sdk_semantics(self):
        for name in ("CallRejected", "ScientificRejection", "StartDeadlineExpired"):
            with self.subTest(name=name):
                foreign_type = type(name, (Exception,), {"__module__": "provider_fixture"})
                received = roundtrip(foreign_type("Foreign failure"))

                self.assertIs(expr1=RemoteScienceError, expr2=type(received))
                self.assertEqual(first="provider_fixture." + name, second=received.remote_type)

        self.assertIs(expr1=StartDeadlineExpired, expr2=type(roundtrip(StartDeadlineExpired("Too late"))))

    def test_independent_failures_retain_explicit_and_implicit_causes(self):
        loading = RuntimeError("Model loading failed")
        loading.__cause__ = OSError("Checkpoint could not be read")
        cleanup = RuntimeError("Model cleanup failed")
        cleanup.__context__ = LookupError("Device owner vanished")
        received = roundtrip(ExceptionGroup("Startup and cleanup", [loading, cleanup]))

        self.assertIsInstance(obj=received, cls=ExceptionGroup)
        self.assertEqual(first="Startup and cleanup", second=received.message)
        self.assertEqual(first=2, second=len(received.exceptions))

        (loading_failure, cleanup_failure) = received.exceptions

        self.assertIs(expr1=OSError, expr2=type(loading_failure.__cause__))
        self.assertEqual(first="Checkpoint could not be read", second=str(loading_failure.__cause__))
        self.assertIs(expr1=RemoteScienceError, expr2=type(cleanup_failure.__context__))
        self.assertIn(member="Device owner vanished", container=str(cleanup_failure.__context__))

    def test_suppressed_context_stays_suppressed(self):
        failure = RuntimeError("Reported failure")
        failure.__context__ = OSError("Hidden context")
        failure.__suppress_context__ = True

        self.assertIsNone(obj=roundtrip(failure).__context__)

    def test_child_traceback_locations_survive_causes_and_groups_without_local_payloads(self):
        def child_spectrum_calculation():
            _private_payload = {"sample": "child-local-payload-canary"}
            _live_model = object()

            raise ValueError("Distinctive child spectrum failure")

        try:
            child_spectrum_calculation()
        except ValueError as child_failure:
            location = child_failure.__traceback__

            while location.tb_next is not None:
                location = location.tb_next

            expected_location = {
                "file": location.tb_frame.f_code.co_filename,
                "function": location.tb_frame.f_code.co_name,
                "line": location.tb_lineno,
            }

            operation_failure = RuntimeError("Child operation failed")
            operation_failure.__cause__ = child_failure

            encoded = frame(
                ExceptionGroup("Child and cleanup failures", [operation_failure, OSError("Cleanup failed")])
            )

        received_group = decode_frame(encoded[4:])
        received = received_group.exceptions[0].__cause__
        evidence = decoded_error_evidence(received)
        wire_failure = json.loads(encoded[4:])["causes"][0]["cause"]
        rendered = "".join(traceback.format_exception(received_group))

        self.assertIs(expr1=ValueError, expr2=type(received))
        self.assertEqual(first="Distinctive child spectrum failure", second=str(received))

        self.assertEqual(
            first=(expected_location["file"], expected_location["function"], expected_location["line"]),
            second=evidence.frames[-1],
        )

        self.assertFalse(expr=evidence.frames_omitted)
        self.assertIsNone(obj=received.__traceback__)

        for location in wire_failure["frames"]:
            self.assertEqual(first={"file", "function", "line"}, second=set(location))

        for diagnostic in (encoded[4:].decode("ascii"), rendered):
            self.assertIn(member="child_spectrum_calculation", container=diagnostic)
            self.assertNotIn(member="child-local-payload-canary", container=diagnostic)
            self.assertNotIn(member="_live_model", container=diagnostic)

        self.assertIn(member=expected_location["file"], container=rendered)
        self.assertIn(member=str(expected_location["line"]), container=rendered)

    def test_child_traceback_limits_keep_innermost_frames_and_mark_omissions(self):
        for filename_length in (MAX_TRACEBACK_LOCATION_CHARACTERS, MAX_TRACEBACK_LOCATION_CHARACTERS + 1):
            with self.subTest(filename_length=filename_length):

                def child_recursive_calculation(depth):
                    if depth:
                        child_recursive_calculation(depth - 1)
                    else:
                        raise RuntimeError("Deep child failure")

                filename = "s" * filename_length

                child_recursive_calculation.__code__ = child_recursive_calculation.__code__.replace(
                    co_filename=filename
                )

                try:
                    child_recursive_calculation(MAX_TRACEBACK_FRAMES + 4)
                except RuntimeError as child_failure:
                    encoded = frame(child_failure)

                received = decode_frame(encoded[4:])
                evidence = decoded_error_evidence(received)
                note = "\n".join(received.__notes__)

                self.assertTrue(expr=evidence.frames_omitted)
                self.assertIn(member="omitted", container=note)
                self.assertLessEqual(a=len(evidence.frames), b=MAX_TRACEBACK_FRAMES)
                self.assertLessEqual(a=len(note), b=MAX_DIAGNOSTIC_CHARACTERS)
                self.assertLess(a=len(encoded), b=MAX_DIAGNOSTIC_CHARACTERS * MAX_TRACEBACK_FRAMES)

                for (file, function, _) in evidence.frames:
                    self.assertLessEqual(a=len(file), b=MAX_TRACEBACK_LOCATION_CHARACTERS)
                    self.assertLessEqual(a=len(function), b=MAX_TRACEBACK_LOCATION_CHARACTERS)

                if filename_length == MAX_TRACEBACK_LOCATION_CHARACTERS:
                    self.assertEqual(first=MAX_TRACEBACK_FRAMES, second=len(evidence.frames))
                    self.assertEqual(first=filename, second=evidence.frames[-1][0])
                    self.assertEqual(first="child_recursive_calculation", second=evidence.frames[-1][1])
                    self.assertIn(member="Diagnostic text omitted", container=note)
                else:
                    self.assertNotIn(member=filename, container=encoded[4:].decode("ascii"))

    def test_remote_traceback_notes_render_location_controls_as_literal_text(self):
        wire_failure = json.loads(frame(RuntimeError("Child failure"))[4:])

        wire_failure["frames"] = [
            {
            "file": "child\n"
            "calculation.py",
            "function": "worker\x1b[31m",
            "line": 12
        }
        ]

        received = decode_frame(json.dumps(wire_failure).encode("ascii"))
        note = "\n".join(received.__notes__)

        self.assertEqual(
            first=(
                "child\n"
                "calculation.py",
                "worker\x1b[31m",
                12
            ),
            second=decoded_error_evidence(received).frames[0]
        )

        self.assertNotIn(member="child\n"
            "calculation.py",
            container=note)

        self.assertNotIn(member="\x1b", container=note)
        self.assertIn(member=r"child\ncalculation.py", container=note)
        self.assertIn(member=r"worker\x1b[31m", container=note)

    def test_malformed_remote_traceback_evidence_is_refused(self):
        wire_failure = json.loads(frame(RuntimeError("Child failure"))[4:])
        valid_location = {"file": "child.py", "function": "child_calculation", "line": 12}
        invalid_frames = [None, {}, "frames", [None], [valid_location] * (MAX_TRACEBACK_FRAMES + 1)]

        for field in valid_location:
            invalid_frames.append([{key: value for (key, value) in valid_location.items() if key != field}])

        for extra_field in ("locals", "source"):
            invalid_frames.append([{**valid_location, extra_field: "private child evidence"}])

        for field in ("file", "function"):
            for value in (None, False, 12, [], {}, "", "x" * (MAX_TRACEBACK_LOCATION_CHARACTERS + 1)):
                invalid_frames.append([{**valid_location, field: value}])

        for value in (None, False, True, 0, -1, 1.5, "12", MAX_TRACEBACK_LINE + 1):
            invalid_frames.append([{**valid_location, "line": value}])

        invalid_evidence = [{**wire_failure, "frames": frames} for frames in invalid_frames]

        invalid_evidence.extend({**wire_failure, "frames_omitted": value} for value in (None, 0, 1, "false", [], {}))

        for missing_field in ("frames", "frames_omitted"):
            invalid_evidence.append({key: value for (key, value) in wire_failure.items() if key != missing_field})

        for error_fields in invalid_evidence:
            with self.subTest(error_fields=error_fields), self.assertRaises(expected_exception=ValueError):
                decode_frame(json.dumps(error_fields).encode("ascii"))

    def test_decoded_failure_facts_compare_across_replies_and_distinguish_changed_causes(self):
        rejection = ScientificRejection(code="missing_spectrum", message="Supply a spectrum")
        rejection.__cause__ = ValueError("Spectrum calibration is missing")
        encoded = frame(ExceptionGroup("Scientific failures", [rejection]))[4:]
        first = decode_frame(encoded)
        repeated = decode_frame(encoded)
        evidence = decoded_error_evidence(first)

        self.assertIsNot(expr1=first.exceptions[0], expr2=repeated.exceptions[0])
        self.assertEqual(first=evidence, second=decoded_error_evidence(repeated))
        self.assertIsNone(obj=decoded_error_evidence(ValueError("Local failure")))

        for change in ("code", "cause_message", "causal_relationship", "frame"):
            with self.subTest(change=change):
                changed = json.loads(encoded)
                child = changed["causes"][0]

                if change == "code":
                    child["code"] = "invalid_spectrum"
                elif change == "cause_message":
                    child["cause"]["message"] = "Spectrum calibration is inconsistent"
                elif change == "causal_relationship":
                    child["context"] = child.pop("cause")
                else:
                    child["cause"]["frames"] = [{"file": "child.py", "function": "calibrate_spectrum", "line": 12}]

                received = decode_frame(json.dumps(changed).encode("ascii"))

                self.assertNotEqual(first=evidence, second=decoded_error_evidence(received))

    def test_decoder_graph_bounds_admit_encoder_limit_markers(self):
        failure = RuntimeError("Deep scientific failure")

        for _ in range(MAX_FAILURE_DEPTH):
            failure = ExceptionGroup(
                "Independent failure " * MAX_DIAGNOSTIC_CHARACTERS,
                [failure] + [
                    OSError("Cleanup failed")
                    for _ in range(MAX_FAILURE_NODES)
                ],
            )

            failure.__cause__ = RuntimeError("Group cause " * MAX_DIAGNOSTIC_CHARACTERS)

        received = roundtrip(failure)
        pending = [decoded_error_evidence(received)]
        (count, omissions) = (0, 0)

        while pending:
            evidence = pending.pop()
            count += 1
            omissions += evidence.frames_omitted

            pending.extend(evidence.causes)

            for cause in (evidence.cause, evidence.context):
                if cause is not None:
                    pending.append(cause)

        self.assertIn(member="Diagnostic text omitted", container=received.message)
        self.assertGreater(a=count, b=MAX_FAILURE_NODES)
        self.assertLessEqual(a=count, b=2 * MAX_FAILURE_NODES)
        self.assertGreater(a=omissions, b=0)

    def test_malformed_failure_graphs_and_oversized_descriptions_are_refused(self):
        leaf = json.loads(frame(RuntimeError("Child failure"))[4:])
        group = json.loads(frame(ExceptionGroup("Scientific failures", [RuntimeError("Child failure")]))[4:])
        too_deep = leaf

        for _ in range(MAX_FAILURE_DEPTH + 1):
            too_deep = {**leaf, "cause": too_deep}

        invalid_evidence = [
            {**leaf, "message": "m" * (MAX_DIAGNOSTIC_CHARACTERS + 1)},
            {**leaf, "original_type": "t" * (MAX_DIAGNOSTIC_CHARACTERS + 1)},
            {**leaf, "cause": {"mapping": {}}},
            {**leaf, "context": None},
            {**group, "causes": [leaf] * (MAX_FAILURE_NODES + 1)},
            {**group, "causes": [{**group, "causes": [leaf] * MAX_FAILURE_NODES}] * 3},
            too_deep,
        ]

        for error_fields in invalid_evidence:
            with self.subTest(error_fields=error_fields), self.assertRaises(expected_exception=ValueError):
                decode_frame(json.dumps(error_fields).encode("ascii"))

    def test_diagnostic_scalar_limits_preserve_complete_values_or_omit_them(self):
        for length in (MAX_DIAGNOSTIC_CHARACTERS, MAX_DIAGNOSTIC_CHARACTERS + 1):
            with self.subTest(length=length):
                module = "t" * (length - 2)
                error_type = type("E", (Exception,), {"__module__": module})
                prefix = "opaque-message-prefix: "
                message = prefix + "m" * (length - len(prefix))
                received = roundtrip(error_type(message))
                evidence = decoded_error_evidence(received)

                if length == MAX_DIAGNOSTIC_CHARACTERS:
                    self.assertEqual(first=message, second=evidence.message)
                    self.assertEqual(first=module + ".E", second=evidence.original_type)
                else:
                    self.assertIn(member="Diagnostic text omitted", container=evidence.message)
                    self.assertIn(member="Diagnostic text omitted", container=evidence.original_type)
                    self.assertNotIn(member=prefix, container=str(received))
                    self.assertNotIn(member="tttt", container=str(received))

    def test_oversized_traceback_note_keeps_its_complete_structured_locations(self):
        wire_failure = json.loads(frame(RuntimeError("Child failure"))[4:])

        locations = [
            {"file": "f" * MAX_TRACEBACK_LOCATION_CHARACTERS, "function": "calculate_spectrum", "line": line}
            for line in (11, 22, 33, 44)
        ]

        wire_failure["frames"] = locations
        received = decode_frame(json.dumps(wire_failure).encode("ascii"))
        evidence = decoded_error_evidence(received)

        self.assertIn(member="Diagnostic text omitted", container="\n".join(received.__notes__))

        self.assertEqual(
            first=tuple(
                (location["file"], location["function"], location["line"])
                for location in locations
            ),
            second=evidence.frames,
        )

        self.assertFalse(expr=evidence.frames_omitted)

    def test_cyclic_and_large_failures_leave_bounded_explicit_diagnostics(self):
        failure = RuntimeError("failure " * MAX_DIAGNOSTIC_CHARACTERS)
        failure.__cause__ = failure
        received = roundtrip(failure)

        self.assertIn(member="Diagnostic text omitted", container=str(received))
        self.assertIs(expr1=RemoteScienceError, expr2=type(received.__cause__))
        self.assertIn(member="cycle or diagnostic limit", container=str(received.__cause__))

        failures = ExceptionGroup("Many failures", [OSError("Cleanup failed") for _ in range(100)])
        received_group = roundtrip(failures)

        self.assertLess(a=len(received_group.exceptions), b=len(failures.exceptions))
        self.assertIn(member="omitted", container=str(received_group.exceptions[-1]))

    def test_invalid_frames_fail_as_protocol_values(self):
        for payload in (
            b'{"record":"NotAnSdkRecord","fields":{}}',
            b'{"mapping":[]}',
            b'{"bytes":"","tuple":[]}',
            b'{"bytes":"","bytes":""}',
            b'{"enum":"Outcome","value":"not_an_outcome"}',
            b'{"error":"CallRejected","message":"Missing code"}',
            b'NaN',
            b'1e999',
        ):
            with self.subTest(payload=payload), self.assertRaises(expected_exception=ValueError):
                decode_frame(payload)

    def test_supported_payload_fits_a_reply_and_excess_is_refused(self):
        payload = b"x" * MAX_PAYLOAD_BYTES

        self.assertEqual(first=payload, second=roundtrip({"ok": True, "value": payload})["value"])

        with self.assertRaises(expected_exception=ValueError):
            frame(payload + b"x")

    def test_header_and_body_share_one_receive_deadline(self):
        (parent_socket, child_socket) = socket.socketpair()

        try:
            child_socket.sendall(frame({"ok": True, "value": None}))

            with patch("provider_core.process_wire.time.monotonic", side_effect=(10, 12)):
                with self.assertRaises(expected_exception=TimeoutError):
                    receive(parent_socket, deadline=11)
        finally:
            parent_socket.close()
            child_socket.close()

    def test_oversized_channel_message_is_refused(self):
        with self.assertRaises(expected_exception=ValueError):
            frame("x" * MAX_FRAME_BYTES)
