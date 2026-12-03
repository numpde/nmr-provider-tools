"""Typed observations reach model feedback only after source and byte admission."""

from dataclasses import dataclass
import unittest

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, sensitivity, snapshot

from provider_core.model_feedback import (
    ModelFeedbackBudgetExceeded,
    UploadDiagnostic,
    UploadFeedback,
    feedback_document,
)

from provider_core.payload import JsonDataclassCodec
from provider_core.validation.upstream.nmr.v1.upload_response import UploadMember, UploadSet


@dataclass
class Observation:
    diagnostic: DiagnosticSnapshot
    complete: bool
    metadata: dict[str, str]


class ModelFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.upload_ref = "upload:sha256:" + "a" * 64
        self.uploads = UploadSet("job:example", (UploadMember(self.upload_ref, "spectrum", 128, None),))
        self.codec = JsonDataclassCodec(format="test.observation.v1", value_type=Observation)

        with sensitivity(Sensitivity.INPUT):
            expected_points = 128
            got_points = 127
            location = Sensitive("OPERATOR-CANARY", Sensitivity.OPERATOR)
            self.error = snapshot(DiagnosticError(t"{expected_points=} but {got_points=}; {location=}"))

        self.value = Observation(self.error, False, {"name": "spectrum"})

    def encode(self, *, maximum_bytes=4096, diagnostic=None, sources=None):
        return UploadFeedback(job_ref="job:example", uploads=self.uploads, maximum_bytes=maximum_bytes).encode(
            codec=self.codec,
            value=self.value,
            sources=(self.upload_ref,) if sources is None else sources,
            diagnostics=(UploadDiagnostic(self.upload_ref, self.error if diagnostic is None else diagnostic),),
        )

    def test_projected_model_view_has_facts_and_ref_without_private_wire_graph(self):
        result = feedback_document(self.encode())

        self.assertFalse(result["complete"])
        self.assertIn("expected_points=128", result["diagnostic"]["message"])
        self.assertIn("got_points=127", result["diagnostic"]["message"])
        self.assertEqual(self.error.occurrence, result["diagnostic"]["diagnostic_ref"])
        self.assertNotIn("OPERATOR-CANARY", str(result))
        self.assertNotIn("nmr.diagnostic.v1", str(result))

    def test_one_upload_grant_covers_independently_attributed_archive_members(self):
        # The API grants the Upload, not an archive-member ACL. The scientific
        # owner supplies member identity; origin UUIDs do not prove that claim.
        @dataclass
        class MemberIssue:
            member: str
            diagnostic: DiagnosticSnapshot

        @dataclass
        class MemberInventory:
            issues: tuple[MemberIssue, ...]

        issues = []

        for member in ("first/spectrum.jdx", "second/spectrum.jdx"):
            with sensitivity(Sensitivity.INPUT, independent=True):
                issues.append(MemberIssue(member, snapshot(DiagnosticError(t"{member=}"))))

        feedback = UploadFeedback(job_ref="job:example", uploads=self.uploads, maximum_bytes=4096)

        projected = feedback.encode(
            codec=JsonDataclassCodec(format="test.members.v1", value_type=MemberInventory),
            value=MemberInventory(tuple(issues)),
            sources=(self.upload_ref,),
            diagnostics=tuple(
                UploadDiagnostic(self.upload_ref, issue.diagnostic)
                for issue in issues
            ),
        )

        document = feedback_document(projected)

        self.assertNotEqual(issues[0].diagnostic.origin, issues[1].diagnostic.origin)

        for (item, original) in zip(document["issues"], issues, strict=True):
            self.assertEqual(original.member, item["member"])
            self.assertIn(original.member, item["diagnostic"]["message"])

    def test_foreign_source_and_unattributed_snapshot_are_refused(self):
        with self.assertRaises(ValueError):
            self.encode(sources=("upload:sha256:" + "b" * 64,))

        with self.assertRaises(Exception):
            self.encode(diagnostic=snapshot(DiagnosticError("Different occurrence")))

    def test_current_job_membership_does_not_authorize_an_undeclared_observation_source(self):
        other = "upload:sha256:" + "b" * 64
        self.uploads = UploadSet("job:example", (*self.uploads.members, UploadMember(other, "other", 128, None)))

        with self.assertRaises(ValueError):
            self.encode(sources=(other,))

    def test_byte_budget_is_after_projection_and_does_not_mutate_science(self):
        self.encode()

        with self.assertRaises(ModelFeedbackBudgetExceeded) as refused:
            self.encode(maximum_bytes=10)

        self.assertEqual(10, refused.exception.maximum_bytes)
        self.assertGreater(refused.exception.encoded_bytes, 10)
        self.assertIs(self.value.diagnostic, self.error)
        self.assertFalse(self.value.complete)

    def test_wrong_job_membership_is_refused_before_encoding(self):
        with self.assertRaises(ValueError):
            UploadFeedback(job_ref="job:other", uploads=self.uploads, maximum_bytes=4096)

    def test_source_rejection_preserves_the_snapshot_and_refuses_foreign_membership(self):
        from provider_core.conversation import ToolConversation
        from tests.fakes.conversation import endpoint

        feedback = UploadFeedback(job_ref="job:example", uploads=self.uploads, maximum_bytes=4096)
        rejection = feedback.reject(upload_ref=self.upload_ref, diagnostic=self.error)

        self.assertEqual(rejection.error.occurrence, self.error.occurrence)
        self.assertEqual(rejection.error.origin, self.error.origin)
        conversation = ToolConversation((endpoint("fixture"),), max_turns=1, secrets=())
        text = conversation.correction_text(rejection)

        self.assertIn("expected_points=128", text)
        self.assertNotIn("OPERATOR-CANARY", text)

        with self.assertRaises(ValueError):
            feedback.reject(upload_ref="upload:sha256:" + "b" * 64, diagnostic=self.error)

    def test_unbound_worker_snapshot_does_not_authorize_its_own_input_facts(self):
        from provider_core.conversation import ToolConversation, ToolRejected
        from tests.fakes.conversation import endpoint

        conversation = ToolConversation((endpoint("fixture"),), max_turns=1, secrets=())
        rejection = ToolRejected(self.error)

        self.assertEqual(self.error.occurrence, rejection.error.occurrence)
        self.assertEqual(frozenset(), rejection.input_origins)
        self.assertNotIn("128", conversation.correction_text(rejection))
        self.assertNotIn("127", conversation.correction_text(rejection))
        self.assertIn("withheld: source", conversation.correction_text(rejection))

    def test_rewrapping_unbound_snapshots_preserves_denied_authority(self):
        from provider_core.conversation import ToolConversation, ToolRejected
        from provider_core.process_wire import decoded_error_evidence, pack, unpack
        from tests.fakes.conversation import endpoint

        with sensitivity(Sensitivity.INPUT, independent=True):
            expected_points = 128
            got_points = 127
            received = unpack(pack(DiagnosticError(t"{expected_points=} but {got_points=}")))

        conversation = ToolConversation((endpoint("fixture"),), max_turns=1, secrets=())
        remote = decoded_error_evidence(received).diagnostic

        for (original, occurrence) in ((self.error, self.error.occurrence), (received, remote.occurrence)):
            rejection = ToolRejected(original)

            for depth in range(3):
                with self.subTest(remote=(original is received), depth=depth):
                    self.assertEqual(frozenset(), rejection.input_origins)
                    self.assertEqual(occurrence, rejection.error.occurrence)
                    text = conversation.correction_text(rejection)

                    self.assertNotIn(
                        "expected_points=128",  # machine-string: This exact rendered input field requires admitted source authority.
                        text,
                    )
                    self.assertNotIn(
                        "got_points=127",  # machine-string: This exact rendered input field requires admitted source authority.
                        text,
                    )
                    self.assertIn("withheld: source", text)

                rejection = ToolRejected(rejection)

        from provider_core.diagnostic_reporting import capture_diagnostic

        attached = ToolRejected("Input inspection failed.")
        attached.__cause__ = received
        captured = capture_diagnostic(attached)
        pending = [captured]
        retained = []

        while pending:
            node = pending.pop()

            if node.occurrence == remote.occurrence:
                retained.append(node)

            pending.extend(node.children)

            if node.cause is not None:
                pending.append(node.cause)

            if node.context is not None:
                pending.append(node.context)

        self.assertTrue(retained, "The attached remote diagnostic disappeared")
        self.assertTrue(all((node.error_type == remote.error_type) for node in retained))
        self.assertNotIn(remote.origin, attached.input_origins)
        self.assertNotIn(
            "expected_points=128",  # machine-string: Attaching remote evidence cannot admit this rendered input field.
            conversation.correction_text(attached),
        )

    def test_rewrapping_admitted_source_preserves_only_its_authority(self):
        from dataclasses import replace
        from provider_core.conversation import ToolConversation, ToolRejected
        from tests.fakes.conversation import endpoint

        with sensitivity(Sensitivity.INPUT, independent=True):
            foreign_count = 937
            foreign = snapshot(DiagnosticError(t"{foreign_count=}"))

        diagnostic = replace(self.error, cause=foreign)
        feedback = UploadFeedback(job_ref="job:example", uploads=self.uploads, maximum_bytes=4096)
        rejection = feedback.reject(upload_ref=self.upload_ref, diagnostic=diagnostic)
        admitted_origins = rejection.input_origins

        self.assertEqual(frozenset({diagnostic.origin}), admitted_origins)
        self.assertNotIn(foreign.origin, admitted_origins)
        conversation = ToolConversation((endpoint("fixture"),), max_turns=1, secrets=())

        for depth in range(3):
            with self.subTest(depth=depth):
                self.assertEqual(admitted_origins, rejection.input_origins)
                self.assertEqual(diagnostic.occurrence, rejection.error.occurrence)
                text = conversation.correction_text(rejection)

                self.assertIn("expected_points=128", text)
                self.assertIn(
                    "got_points=127",  # machine-string: The exact field proves admitted source facts remain visible.
                    text,
                )
                self.assertNotIn(
                    "foreign_count=937",  # machine-string: The exact foreign-source field must remain withheld after wrapping.
                    text,
                )
                self.assertNotIn("OPERATOR-CANARY", text)

            rejection = ToolRejected(rejection)

    def test_feedback_is_frozen_before_metadata_changes(self):
        projected = self.encode()
        self.value.metadata["name"] = "mutated"

        self.assertEqual("spectrum", feedback_document(projected)["metadata"]["name"])

    def test_actual_tool_message_reuses_the_same_bounded_json_value(self):
        from provider_core.conversation import ToolConversation
        from tests.fakes.conversation import endpoint

        self.value.metadata["name"] = "Unicode 雪 and escaped \"text\""
        projected = self.encode()
        conversation = ToolConversation((endpoint("fixture"),), max_turns=1, secrets=())

        conversation._feedback("inspection", projected)
        self.assertEqual(projected.content, conversation._messages[-1]["content"].encode("ascii"))
