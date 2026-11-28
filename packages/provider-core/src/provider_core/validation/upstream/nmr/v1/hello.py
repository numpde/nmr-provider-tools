"""Admit a complete announcement and its identity-bound receipt.

Authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
nmr_api/provider/routes.py::PROVIDER_HELLO_ROUTE,
nmr_api/provider/schemas/hello_{request,response}.v1.schema.json and
nmr_api/operations/provider_directory.py::ProviderHelloCommand.
Adapts SECS 7356c354368f2355d3ab5cef00cf48c67cea9c2c,
src/secs_inference/provider/hello.py:72-151, reusing core's existing admission.
Composition owns content, cadence and whether a current snapshot should be sent.
"""

from provider_core.container_guard import require_container

require_container()

from dataclasses import dataclass, field
from datetime import datetime

from provider_core.validation.upstream.nmr.v1.attempt_request import require_analysis_kind
from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.response_json import ResponseRejected, read_document
from provider_core.validation.upstream.nmr.v1.timestamps import read_timestamp
from provider_core.validation.errors import ValueRejected
from provider_core.type_requirements import require_type

# The pinned Hello response owns this byte ceiling.
# repo-check: allow-module-constant
HELLO_RESPONSE_BYTES = 65536


@dataclass(frozen=True, slots=True)
class AnalysisOffering:
    analysis_kind_ref: str  # repo-check: allow-identifier-type -- Offering-defined API name; require_analysis_kind checks its syntax.
    description: str = field(repr=False)

    def __post_init__(self):
        require_analysis_kind(self.analysis_kind_ref)
        _require_text(self.description, "offering description", 1024)


@dataclass(frozen=True, slots=True)
class HelloAccepted:
    """Server acceptance then, not readiness or a promise the snapshot is current."""

    provider_ref: str  # repo-check: allow-identifier-type -- API receipt principal bound to the expected provider by read_hello.
    accepted_at: datetime


def _require_text(announcement_text, field_name, maximum_characters):
    require_type(announcement_text, str)
    min_characters = 1

    if not (min_characters <= len(announcement_text) <= maximum_characters):
        field_name = Sensitive(field_name, Sensitivity.PUBLIC)
        min_characters = Sensitive(min_characters, Sensitivity.PUBLIC)
        maximum_characters = Sensitive(maximum_characters, Sensitivity.PUBLIC)
        announcement_character_count = Sensitive(len(announcement_text), Sensitivity.PUBLIC)
        raise ValueRejected(t"Cannot announce provider: {field_name=}: expected {min_characters=} ≤ {announcement_character_count=} ≤ {maximum_characters=}")

    # These API fields forbid NUL; U+D800–U+DFFF are surrogates, not Unicode scalar values
    if not (("\0" not in announcement_text) and not any((0xD800 <= ord(character) <= 0xDFFF) for character in announcement_text)):
        field_name = Sensitive(field_name, Sensitivity.PUBLIC)
        raise ValueRejected(t"Cannot announce provider: {field_name=} should contain no NUL or surrogate characters")


def require_hello_inputs(*, display_name, description, analysis_offerings):
    """Admit the complete snapshot without selecting its content or cadence."""

    _require_text(display_name, "display name", 128)
    _require_text(description, "description", 1024)

    require_type(analysis_offerings, tuple)
    max_analysis_offering_count = 64

    if not (len(analysis_offerings) <= max_analysis_offering_count):
        max_analysis_offering_count = Sensitive(max_analysis_offering_count, Sensitivity.PUBLIC)
        raise ValueRejected(t"Cannot announce provider: {len(analysis_offerings)=} exceeds {max_analysis_offering_count=}")

    kinds = set()

    for offering in analysis_offerings:
        require_type(offering, AnalysisOffering)

        if not (offering.analysis_kind_ref not in kinds):
            raise ValueRejected(t"Cannot announce provider: {offering.analysis_kind_ref=} should be unique")

        kinds.add(offering.analysis_kind_ref)


def require_hello_body_size(body):
    """Apply the route ceiling to the actual UTF-8 encoding, not character counts."""
    max_hello_bytes = 512 * 1024

    if not (len(body) <= max_hello_bytes):
        max_hello_bytes = Sensitive(max_hello_bytes, Sensitivity.PUBLIC)
        raise ValueRejected(t"Cannot announce provider: {len(body)=} exceeds {max_hello_bytes=}")


def read_hello(raw, *, provider_ref):
    """Bind a closed receipt to composition's expected provider, never to key spelling."""
    hello_receipt = read_document(raw, HELLO_RESPONSE_BYTES)

    require_type(hello_receipt, dict, error_factory=ResponseRejected.from_type_error)

    receipt_fields = set(hello_receipt)
    expected_fields = {"schema_id", "provider_ref", "accepted_at"}

    if not (receipt_fields == expected_fields):
        observed_field_names = tuple(sorted(receipt_fields))
        unexpected_field_count = Sensitive(len(receipt_fields - expected_fields), Sensitivity.OPERATOR)
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)
        raise ResponseRejected(t"{unexpected_field_count=}; {observed_field_names=} should match {required_field_names=}")

    if not (hello_receipt["schema_id"] == (expected_schema_id := "nmr.provider.hello_response.v1")):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{hello_receipt['schema_id']=} should match {expected_schema_id=}")

    if not (hello_receipt["provider_ref"] == provider_ref):
        raise ResponseRejected(t"{hello_receipt['provider_ref']=} should match {provider_ref=}")

    return HelloAccepted(provider_ref, read_timestamp(hello_receipt["accepted_at"]))
