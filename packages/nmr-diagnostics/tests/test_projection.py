"""Projection refusals expose constraints without rendering private inputs."""

import json
import unittest

from nmr_diagnostics import DiagnosticError, Sensitivity, project, snapshot


class ProjectionBoundaryTests(unittest.TestCase):
    """The export boundary owns its disclosure and byte-budget refusals."""

    def test_wrong_input_kinds_do_not_render_the_rejected_objects(self) -> None:
        class PrivateInput:
            def __repr__(self) -> str:
                raise AssertionError('Projection must not render rejected private objects')

        private_input = PrivateInput()
        captured = snapshot(DiagnosticError('failure'))

        with self.assertRaises(TypeError) as refusal:
            project(private_input, allowed=frozenset(), origins=frozenset())

        self.assertIn('type(captured)', str(refusal.exception))
        self.assertIn('DiagnosticSnapshot', str(refusal.exception))

        for allowance in (private_input, True, None, 512.0):
            with self.subTest(allowance_type=type(allowance)):
                with self.assertRaises(ValueError) as refusal:
                    project(captured, allowed=frozenset(), origins=frozenset(), maximum_bytes=allowance)

                self.assertIn('type(maximum_bytes)', str(refusal.exception))
                self.assertIn('512 and 4096 inclusive', str(refusal.exception))

    def test_budget_edges_preserve_the_actual_json_bound(self) -> None:
        captured = snapshot(DiagnosticError('failure'))

        for allowance in (0, 511, 4097):
            with self.subTest(allowance=allowance):
                with self.assertRaises(ValueError) as refusal:
                    project(captured, allowed=frozenset(), origins=frozenset(), maximum_bytes=allowance)

                self.assertIn(f'maximum_bytes={allowance}', str(refusal.exception))

        for allowance in (512, 4096):
            projected = project(captured, allowed=frozenset(), origins=frozenset(), maximum_bytes=allowance)
            encoded = json.dumps(projected, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode('ascii')

            self.assertLessEqual(len(encoded), allowance)

    def test_nonexportable_categories_explain_the_disclosure_boundary(self) -> None:
        captured = snapshot(DiagnosticError('failure'))

        for category in (Sensitivity.OPERATOR, Sensitivity.SECRET):
            with self.subTest(category=category):
                with self.assertRaises(ValueError) as refusal:
                    project(captured, allowed=frozenset({category}), origins=frozenset())

                self.assertIn('allow only PUBLIC and INPUT', str(refusal.exception))
                self.assertIn('cannot be exported', str(refusal.exception))
