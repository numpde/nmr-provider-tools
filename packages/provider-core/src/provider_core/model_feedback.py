"""Freeze a typed source observation for the current model conversation.

The scientific adapter identifies its source references; this owner checks them
against the actual API membership and renders diagnostics before JSON encoding.
The whole projected document, including metadata, must fit before any output.
Private diagnostic wire JSON is never model feedback.
"""

from provider_core.container_guard import require_container

require_container()

from dataclasses import dataclass, field
import json

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitivity, render, sensitivity

from provider_core._json_schema import _adapter
from provider_core.payload import JsonDataclassCodec
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.upload_response import UploadSet


class ModelFeedbackBudgetExceeded(DiagnosticError, ValueError):
    """A valid inspection needs a narrower source before model delivery.

    Providers may map this condition to tool correction. Attribution, schema and
    other projection failures are not this condition and must not be softened.
    """

    def __init__(self, *, encoded_bytes: int, maximum_bytes: int):
        with sensitivity(Sensitivity.INPUT):
            super().__init__(t"Inspection reply: {encoded_bytes=} exceeds {maximum_bytes=}. Inspect an exact member to narrow the scope.")
        self.encoded_bytes = encoded_bytes
        self.maximum_bytes = maximum_bytes


@dataclass(frozen=True, slots=True)
class UploadDiagnostic:
    """A scientific owner's attribution of one issue to an Upload read."""

    upload_ref: str
    diagnostic: DiagnosticSnapshot = field(repr=False)


@dataclass(frozen=True, slots=True)
class _ProjectedFeedback:
    content: bytes = field(repr=False)


def feedback_document(value):
    """Reuse the exact admitted view in conversation feedback and history."""
    return json.loads(value.content) if type(value) is _ProjectedFeedback else value


class UploadFeedback:
    """One current Job's observed membership and model output allowance.

    Construct from the retained acquisition owner's UploadSet, never a worker's
    asserted membership. The reviewed scientific adapter must enumerate every
    representation/source reference as well as each issue's root attribution.
    This is not automatic provenance inference from arbitrary dataclass fields.
    """

    def __init__(self, *, job_ref: str, uploads: UploadSet, maximum_bytes: int, secrets: tuple[str, ...] = (), reporting=None):
        from provider_core.diagnostic_reporting import ReportingSettings

        self.reporting = ReportingSettings.load() if reporting is None else reporting
        require_type(uploads, UploadSet)
        require_type(maximum_bytes, int)
        if uploads.job_ref != job_ref:
            raise ValueError("Model feedback membership belongs to another Job")
        if maximum_bytes <= 0:
            raise ValueError("Model feedback byte allowance must be positive")
        self.uploads = uploads
        self.maximum_bytes = maximum_bytes
        self.secrets = tuple(secrets)

    def reject(self, *, upload_ref: str, diagnostic: DiagnosticSnapshot):
        """Preserve an original read rejection after current-source admission.

        The provider maps this control signal to its model conversation. The
        conversation owns projection and history, using the same snapshot rather
        than a preformatted reason or a second scientific error wrapper.
        """
        from provider_core.conversation_errors import ToolRejected

        require_type(diagnostic, DiagnosticSnapshot)
        if upload_ref not in {member.upload_ref for member in self.uploads.members}:
            raise ValueError("Rejected source is outside current Job membership")
        return ToolRejected._from_admitted_source(diagnostic, diagnostic_secrets=self.secrets)

    def encode[T](self, *, codec: JsonDataclassCodec[T], value: T, sources: tuple[str, ...], diagnostics: tuple[UploadDiagnostic, ...]):
        """Return an immutable projected value suitable for ToolReply.

        Missing/foreign attribution refuses the whole document before output.
        A root's attribution does not authorize a separately originated cause.
        The caller retains its scientific Inventory when projection is refused.
        """
        from provider_core.diagnostics import operator_redactor

        require_type(codec, JsonDataclassCodec)
        require_type(value, codec.value_type)
        membership = {member.upload_ref for member in self.uploads.members}
        if not set(sources).issubset(membership):
            raise ValueError("Model feedback refers to an Upload outside current Job membership")
        attributed = {}
        for binding in diagnostics:
            require_type(binding, UploadDiagnostic)
            require_type(binding.diagnostic, DiagnosticSnapshot)
            if binding.upload_ref not in membership:
                raise ValueError("Diagnostic source is outside current Job membership")
            if binding.upload_ref not in sources:
                raise ValueError("Diagnostic source is outside the declared observation sources")
            previous = attributed.get(binding.diagnostic.occurrence)
            if previous is not None and previous != binding:
                raise ValueError("One diagnostic occurrence cannot acquire conflicting source attributions")
            attributed[binding.diagnostic.occurrence] = binding
        redact = operator_redactor(secrets=self.secrets)

        def project(captured):
            binding = attributed.get(captured.occurrence)
            if binding is None or binding.diagnostic != captured:
                raise ValueError("Model feedback diagnostic lacks its admitted source attribution")
            admitted = captured.redacted(redact)
            origins = frozenset() if captured.origin is None else frozenset({captured.origin})
            return {
                "diagnostic_ref": captured.occurrence,
                "message": render(admitted, allowed=self.reporting.diagnostic_categories.model_categories, origins=origins),
            }

        document = _adapter(value_type=codec.value_type).dump_python(
            value, mode="json", warnings="error", context={"diagnostic_projector": project},
        )

        def scrub(item):
            if type(item) is str:
                return redact(item)
            if type(item) is list:
                return [scrub(child) for child in item]
            if type(item) is dict:
                admitted = {}
                for key, child in item.items():
                    public_key = redact(key)
                    if public_key in admitted:
                        raise ValueError("Redaction would merge distinct model-feedback fields")
                    admitted[public_key] = scrub(child)
                return admitted
            return item

        content = json.dumps(scrub(document), allow_nan=False, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
        if len(content) > self.maximum_bytes:
            raise ModelFeedbackBudgetExceeded(encoded_bytes=len(content), maximum_bytes=self.maximum_bytes)
        return _ProjectedFeedback(content)
