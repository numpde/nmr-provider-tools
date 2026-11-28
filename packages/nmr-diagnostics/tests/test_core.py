"""Producer facts survive context exit without granting disclosure permission."""

import gc
import unittest
import weakref

from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, render, sensitivity, snapshot


class SpectrumReadError(DiagnosticError, ValueError):
    pass


class DiagnosticTests(unittest.TestCase):
    def test_owned_cause_survives_suppressed_python_context(self):
        class ReadRejected(Exception):
            def __init__(self, cause):
                self.cause = cause
                super().__init__("Cannot read startup file")

        try:
            try:
                raise FileNotFoundError(2, "PRIVATE-PATH")
            except FileNotFoundError as cause:
                raise ReadRejected(cause) from None
        except ReadRejected as error:
            captured = snapshot(error, related=lambda item: iter((item.cause,)) if isinstance(item, ReadRejected) else iter(()))

        self.assertIsNone(captured.context)
        self.assertEqual(1, len(captured.children))
        self.assertEqual("FileNotFoundError", captured.children[0].error_type)
        self.assertNotIn("PRIVATE-PATH", render(captured))

    def test_owned_relation_does_not_duplicate_captured_native_chain(self):
        for explicit in (False, True):
            try:
                try:
                    raise FileNotFoundError(2, "PRIVATE-PATH")
                except FileNotFoundError as cause:
                    if explicit:
                        raise RuntimeError("Cannot read startup file") from cause
                    raise RuntimeError("Cannot read startup file")
            except RuntimeError as error:
                captured = snapshot(error, related=lambda item: iter((item.__context__,)) if isinstance(item, RuntimeError) else iter(()))

            self.assertEqual((), captured.children)
            self.assertEqual("FileNotFoundError", (captured.cause if explicit else captured.context).error_type)

    def test_reviewed_native_details_stay_on_the_original_unbound_node(self):
        def details(error):
            operation_count = Sensitive(7, Sensitivity.OPERATOR)
            return t"{operation_count=}"

        with sensitivity(Sensitivity.INPUT):
            captured = snapshot(ValueError("unreviewed args"), details=details)
        self.assertIsNone(captured.origin)
        self.assertEqual((), captured.children)
        self.assertIn("operation_count=7", render(captured, allowed=frozenset({Sensitivity.OPERATOR}), origins=frozenset()))
        self.assertNotIn("unreviewed args", render(captured, allowed=frozenset({Sensitivity.OPERATOR})))

    def test_independent_entry_scopes_override_a_copied_parent_origin(self):
        with sensitivity(Sensitivity.INPUT):
            with sensitivity(Sensitivity.INPUT, independent=True):
                expected_points = 11
                first = snapshot(DiagnosticError(t"{expected_points=}"))
            with sensitivity(Sensitivity.INPUT, independent=True):
                expected_points = 27
                second = snapshot(DiagnosticError(t"{expected_points=}"))
        self.assertNotEqual(first.origin, second.origin)
        view = render(second, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({first.origin}))
        self.assertNotIn("27", view)
        self.assertIn("withheld: source", view)

    def test_source_filter_does_not_relabel_an_independent_cause(self):
        with sensitivity(Sensitivity.INPUT):
            first_count = 11
            first = DiagnosticError(t"{first_count=}")
        with sensitivity(Sensitivity.INPUT):
            second_count = 27
            second = DiagnosticError(t"{second_count=}")
        first.__cause__ = second
        captured = snapshot(first)
        self.assertNotEqual(captured.origin, captured.cause.origin)
        view = render(captured, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        self.assertIn("11", view)
        self.assertNotIn("27", view)
        self.assertIn("withheld: source", view)

    def test_nested_context_preserves_origin_for_the_same_read(self):
        with sensitivity(Sensitivity.INPUT):
            expected_points = 20
            cause = DiagnosticError(t"{expected_points=}")
            with sensitivity(Sensitivity.INPUT):
                got_points = 19
                outer = DiagnosticError(t"{got_points=}")
        outer.__cause__ = cause
        captured = snapshot(outer)
        self.assertEqual(captured.origin, captured.cause.origin)
        view = render(captured, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        self.assertIn("20", view)
        self.assertIn("19", view)

    def test_frozen_call_site_is_operator_only_without_retaining_frames(self):
        def decode():
            try:
                raise SpectrumReadError("Cannot decode selected spectrum")
            except SpectrumReadError as error:
                return (snapshot(error), error.__traceback__.tb_lineno)

        (captured, failure_line) = decode()

        self.assertEqual(__file__, captured.locations[-1].file.scalar)
        self.assertEqual("decode", captured.locations[-1].function.scalar)
        self.assertEqual(failure_line, captured.locations[-1].line.scalar)
        self.assertNotIn(__file__, render(captured, allowed=frozenset({Sensitivity.INPUT})))
        self.assertIn(__file__, render(captured, allowed=frozenset({Sensitivity.OPERATOR})))

    def test_deep_traceback_retains_bounded_locations_with_omission_marker(self):
        def nested(depth):
            if depth > 0:
                return nested(depth - 1)

            raise SpectrumReadError("Cannot decode")

        try:
            nested(12)
        except SpectrumReadError as error:
            captured = snapshot(error)

        self.assertEqual(8, len(captured.locations))
        self.assertTrue(captured.omitted)
        self.assertIn("evidence omitted", render(captured))

    def test_reader_decorator_restores_context_after_success_and_failure(self):
        @sensitivity(Sensitivity.INPUT)
        def read(fail):
            points = 8
            error = SpectrumReadError(t"{points=}")

            if fail:
                raise error

            return error

        for fail in (False, True, False):
            try:
                error = read(fail)
            except SpectrumReadError as failure:
                error = failure

            self.assertIn(
                "points=8",  # machine-string: Assert the renderer's exact debug-field output, including its captured number.
                render(error, allowed=frozenset({Sensitivity.INPUT})),
            )

            points = 9
            outside = DiagnosticError(t"{points=}")

            self.assertNotIn(
                "points=9",  # machine-string: Assert the renderer's exact debug-field output, including its captured number.
                render(outside, allowed=frozenset({Sensitivity.INPUT})),
            )

    def test_domain_error_preserves_counts_and_value_error_handling(self):
        (expected_points, got_points) = (8193, 8192)

        with sensitivity(Sensitivity.INPUT):
            error = SpectrumReadError(t"{expected_points=} but {got_points=}")

        self.assertIsInstance(error, ValueError)
        self.assertEqual("expected_points=[withheld] but got_points=[withheld]", str(error))
        self.assertNotIn("8193", repr(error))

        self.assertEqual(
            "SpectrumReadError: expected_points=8193 but got_points=8192",  # machine-string: Assert the exact authorized count-pair output, independently of the renderer.
            render(error, allowed=frozenset({Sensitivity.INPUT})),
        )

    def test_operator_field_does_not_erase_useful_counts(self):
        with sensitivity(Sensitivity.INPUT):
            location = Sensitive("PRIVATE-CANARY", level=Sensitivity.OPERATOR)
            expected_points = 10
            error = SpectrumReadError(t"{location=}; {expected_points=}")

        self.assertNotIn("PRIVATE-CANARY", str(location))
        self.assertNotIn("PRIVATE-CANARY", render(error, allowed=frozenset({Sensitivity.INPUT})))

        self.assertIn(
            "expected_points=10",  # machine-string: Assert the count remains visible beside a withheld operator field.
            render(error, allowed=frozenset({Sensitivity.INPUT})),
        )

        self.assertIn("PRIVATE-CANARY", render(error, allowed=frozenset({Sensitivity.OPERATOR})))

    def test_mutation_and_scope_exit_do_not_change_evidence(self):
        values = [1, 2]

        with sensitivity(Sensitivity.INPUT):
            error = SpectrumReadError(t"{values=}")

        values.append(999)
        captured = snapshot(error)

        self.assertIn("values=[1, 2]", render(captured, allowed=frozenset({Sensitivity.INPUT})))
        self.assertNotIn("999", render(captured, allowed=frozenset({Sensitivity.INPUT})))
        self.assertEqual(captured.occurrence, snapshot(error).occurrence)

    def test_nested_wrapper_cannot_downgrade_secret(self):
        value = Sensitive(Sensitive("PRIVATE-CANARY", Sensitivity.SECRET), Sensitivity.PUBLIC)
        error = DiagnosticError(t"{value=}")

        self.assertNotIn("PRIVATE-CANARY", render(error, allowed=frozenset(Sensitivity)))

    def test_unknown_values_do_not_execute_formatters(self):
        class Unsafe:
            def __repr__(self):
                raise AssertionError("formatter must not execute")

        value = Sensitive(Unsafe(), Sensitivity.INPUT)
        error = DiagnosticError(t"{value=!r}")

        self.assertIn("unsupported value", render(error, allowed=frozenset({Sensitivity.INPUT})))

    def test_cause_captured_after_raise_and_foreign_args_stay_external(self):
        try:
            try:
                raise ValueError("FOREIGN-CANARY")
            except ValueError as cause:
                with sensitivity(Sensitivity.INPUT):
                    points = 8

                    raise SpectrumReadError(t"{points=}") from cause
        except SpectrumReadError as error:
            captured = snapshot(error)

        output = render(captured, allowed=frozenset({Sensitivity.INPUT}))

        self.assertIn(
            "points=8",  # machine-string: Assert the captured count survives native cause capture.
            output,
        )

        self.assertIn("Caused by ValueError", output)
        self.assertNotIn("FOREIGN-CANARY", output)
        self.assertIn("FOREIGN-CANARY", render(captured, allowed=frozenset({Sensitivity.EXTERNAL})))

    def test_snapshot_does_not_retain_traceback_locals(self):
        class Payload:
            pass

        def fail():
            local = Payload()
            reference = weakref.ref(local)

            try:
                raise DiagnosticError("decode failed")
            except DiagnosticError as error:
                return (snapshot(error), reference)

        (captured, reference) = fail()

        gc.collect()
        self.assertIsNone(reference())
        self.assertIn("decode failed", render(captured))

    def test_cycles_groups_and_hostile_foreign_str(self):
        class ForeignError(Exception):
            def __str__(self):
                raise AssertionError("foreign formatter must not execute")

        cause = ForeignError("FOREIGN-CANARY")
        cause.__cause__ = cause
        error = ExceptionGroup("group", [cause, DiagnosticError("cleanup failed")])
        output = render(snapshot(error))

        self.assertIn("cleanup failed", output)
        self.assertIn("cause omitted", output)
        self.assertNotIn("FOREIGN-CANARY", output)

    def test_unknown_context_does_not_default_to_public(self):
        name = "PRIVATE-CANARY"
        error = DiagnosticError(t"{name=}")

        self.assertNotIn(name, render(error, allowed=frozenset({Sensitivity.PUBLIC})))

    def test_bad_format_and_large_values_do_not_replace_failure(self):
        with sensitivity(Sensitivity.INPUT):
            number = 3.5
            invalid = DiagnosticError(t"{number=:100000000f}")
            nonfinite = float("nan")
            error = DiagnosticError(t"{nonfinite=}")

        self.assertIn("unavailable: format spec", render(invalid, allowed=frozenset({Sensitivity.INPUT})))
        self.assertIn("nan", render(error, allowed=frozenset({Sensitivity.INPUT})))


if __name__ == "__main__":
    unittest.main()
