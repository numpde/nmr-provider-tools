"""Producer facts survive context exit without granting disclosure permission."""

import gc
import unittest
import weakref

from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, project, render, sensitivity, snapshot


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


class StructuredProjectionTests(unittest.TestCase):
    def test_private_wire_type_name_does_not_erase_safe_cause_evidence(self):
        from dataclasses import replace
        from nmr_diagnostics import DiagnosticCodec
        error = ValueError("foreign prose")
        error.__cause__ = DiagnosticError("Useful reader operation")
        # Private codec text permits characters forbidden in API persistence.
        captured = replace(snapshot(error), error_type="bad\x00name")
        received = DiagnosticCodec().decode(DiagnosticCodec().encode(captured))
        view = project(received, allowed=frozenset({Sensitivity.PUBLIC}), origins=frozenset())
        self.assertIsNone(view["nodes"][0]["error_type"])
        self.assertTrue(view["nodes"][0]["omitted"])
        self.assertEqual(["Useful reader operation"], view["nodes"][1]["message"])

    def test_groups_and_owner_relations_share_the_same_capture_bound(self):
        from nmr_diagnostics import DiagnosticCodec
        group = ExceptionGroup("read failures", [ValueError("bad") for _ in range(32)])
        extra = DiagnosticError("another failure")
        captured = snapshot(group, related=lambda error: iter((extra,)) if error is group else iter(()))
        self.assertEqual(32, len(captured.children))
        self.assertTrue(captured.omitted)
        DiagnosticCodec().decode(DiagnosticCodec().encode(captured))

    def test_wrapping_an_already_bounded_graph_keeps_its_useful_root(self):
        from nmr_diagnostics import DiagnosticCodec
        with sensitivity(Sensitivity.INPUT):
            error = DiagnosticError("deep cause")
            for _ in range(7):
                wrapper = DiagnosticError("reader context")
                wrapper.__cause__ = error
                error = wrapper
            expected_points = 8193
            wrapper = DiagnosticError(t"{expected_points=}")
            wrapper.__cause__ = error
        retained = snapshot(wrapper)
        DiagnosticCodec().encode(retained)
        combined = snapshot(RuntimeError("interpreter failure"), related=lambda _: iter((retained,)))
        decoded = DiagnosticCodec().decode(DiagnosticCodec().encode(combined))
        self.assertEqual(retained.occurrence, decoded.children[0].occurrence)
        self.assertIn("expected_points=8193", render(decoded, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({retained.origin})))
        self.assertIn("omitted", render(decoded))

    def test_caller_cannot_expand_the_structured_view_hard_limit(self):
        captured = snapshot(DiagnosticError("failure"))
        with self.assertRaises(ValueError):
            project(captured, allowed=frozenset(), origins=frozenset(), maximum_bytes=4097)

    def test_typed_debug_fields_and_cause_identity_survive_without_private_values(self):
        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign_count = 937
            foreign = DiagnosticError(t"{foreign_count=}")
        with sensitivity(Sensitivity.INPUT, independent=True):
            expected_points = 8193
            got_points = 8192
            path = Sensitive("PRIVATE-PATH", Sensitivity.OPERATOR)
            secret = Sensitive("PRIVATE-SECRET", Sensitivity.SECRET)
            error = DiagnosticError(t"{expected_points=} but {got_points=}; {path=}; {secret=}")
        error.__cause__ = foreign
        captured = snapshot(error)
        view = project(captured, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        root, cause = view["nodes"]
        self.assertEqual(captured.occurrence, root["occurrence"])
        self.assertEqual(captured.cause.occurrence, cause["occurrence"])
        self.assertEqual(1, root["cause"])
        facts = [part for part in root["message"] if type(part) is dict and "value" in part]
        self.assertEqual([8193, 8192], [part["value"] for part in facts])
        self.assertEqual(["8193", "8192"], [part["text"] for part in facts])
        self.assertNotIn("PRIVATE", str(view))
        self.assertNotIn("937", str(cause["message"]))
        self.assertIn({"withheld": True}, cause["message"])

    def test_nested_private_scalar_prevents_promoting_an_entire_tuple(self):
        with sensitivity(Sensitivity.INPUT):
            values = (12, Sensitive("PRIVATE-TUPLE", Sensitivity.OPERATOR))
            captured = snapshot(DiagnosticError(t"{values=}"))
        view = project(captured, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        self.assertEqual(["values=", {"withheld": True}], view["nodes"][0]["message"])
        self.assertNotIn("PRIVATE-TUPLE", str(view))

    def test_nonfinite_evidence_has_explicit_json_tags(self):
        import json
        with sensitivity(Sensitivity.INPUT):
            observed = (float("nan"), float("inf"), float("-inf"))
            captured = snapshot(DiagnosticError(t"{observed=}"))
        view = project(captured, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        encoded = json.dumps(view, allow_nan=False)
        self.assertIn('"nonfinite": "nan"', encoded)
        self.assertEqual([{"nonfinite": "nan"}, {"nonfinite": "+inf"}, {"nonfinite": "-inf"}], view["nodes"][0]["message"][1]["value"])

    def test_large_group_keeps_root_identity_and_explicit_reduction_within_wire_budget(self):
        import json
        with sensitivity(Sensitivity.INPUT):
            errors = [DiagnosticError("A" * 1000) for _ in range(32)]
            captured = snapshot(ExceptionGroup("unreviewed", errors))
        view = project(captured, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT}), origins=frozenset(), maximum_bytes=1024)
        self.assertLessEqual(len(json.dumps(view, ensure_ascii=True, separators=(",", ":")).encode()), 1024)
        self.assertEqual(captured.occurrence, view["nodes"][0]["occurrence"])
        self.assertTrue(any(node["omitted"] for node in view["nodes"]))
        for index, node in enumerate(view["nodes"]):
            for child in node["children"]:
                self.assertTrue(index < child < len(view["nodes"]))

    def test_invalid_database_scalars_are_withheld_without_falsifying_their_value(self):
        with sensitivity(Sensitivity.INPUT):
            source_text = "private\x00input"
            captured = snapshot(DiagnosticError(t"{source_text=}"))
        view = project(captured, allowed=frozenset({Sensitivity.INPUT}), origins=frozenset({captured.origin}))
        self.assertEqual({"withheld": True}, view["nodes"][0]["message"][1])


if __name__ == "__main__":
    unittest.main()
