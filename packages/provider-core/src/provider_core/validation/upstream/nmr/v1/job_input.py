"""Admit exact instructions bound to the caller's authenticated Job/feed facts.

Wire authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
nmr_api/provider/schemas/job_input_read_response.v1.schema.json. Response ceiling
and consistency precedent: magnet-deploy c5813ee35cfbb1c98a5cc5d20a94787271f26486,
magnet_provider/job_input.py. This module verifies consistency, not network trust.
"""

from provider_core.container_guard import require_container

require_container()

import base64
import hashlib
import re
from dataclasses import dataclass, field

from provider_core.response_json import ResponseRejected, read_document
from nmr_diagnostics import Sensitive, Sensitivity
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.job_refs import JOB_REF_PATTERN

# The admitted input profile has this fixed protocol identity.
# repo-check: allow-module-constant
INPUT_SCHEMA = "nmr.job.specification.text.v1"

# The pinned input response has this fixed protocol identity.
# repo-check: allow-module-constant
RESPONSE_SCHEMA = "nmr.provider.job_input.read.response.v1"

# The protocol bounds exact Job input bytes before scientific admission.
# repo-check: allow-module-constant
MAX_INPUT_BYTES = 65536

# The pinned input response has this byte ceiling.
# repo-check: allow-module-constant
MAX_RESPONSE_BYTES = 131072


class JobInputRejected(ResponseRejected):
    """An observed input fails the wire/identity contract, before scientific work."""


def _input_type_error(diagnostic: str) -> JobInputRejected:
    input_type_mismatch = Sensitive(diagnostic, Sensitivity.OPERATOR)
    return JobInputRejected(t"{input_type_mismatch=}")


@dataclass(frozen=True, slots=True)
class FeedInputFacts:
    """Admitted identity facts; they do not themselves grant access to a Job."""

    job_ref: str  # repo-check: allow-identifier-type -- API Job identity; this constructor checks JOB_REF_PATTERN.
    input_schema_id: str
    input_fingerprint: str
    input_byte_length: int

    def __post_init__(self):
        require_type(self.job_ref, str, error_factory=_input_type_error)

        if not re.fullmatch((expected_pattern := JOB_REF_PATTERN), self.job_ref):
            expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)
            raise JobInputRejected(t"{self.job_ref=} should match {expected_pattern=}")

        if not (self.input_schema_id == INPUT_SCHEMA):
            required_input_schema = Sensitive(INPUT_SCHEMA, Sensitivity.PUBLIC)
            raise JobInputRejected(t"{self.input_schema_id=} should match {required_input_schema=}")

        require_type(self.input_fingerprint, str, error_factory=_input_type_error)

        if not re.fullmatch((expected_pattern := r"sha256:[0-9a-f]{64}"), self.input_fingerprint):
            expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)
            raise JobInputRejected(t"{self.input_fingerprint=} should match {expected_pattern=}")

        require_type(self.input_byte_length, int, error_factory=_input_type_error)

        min_input_bytes = 1

        if not (min_input_bytes <= self.input_byte_length <= MAX_INPUT_BYTES):
            min_input_bytes = Sensitive(min_input_bytes, Sensitivity.OPERATOR)
            maximum_input_bytes = Sensitive(MAX_INPUT_BYTES, Sensitivity.OPERATOR)
            raise JobInputRejected(t"{self.input_byte_length=} should be between {min_input_bytes=} and {maximum_input_bytes=}")


@dataclass(frozen=True, slots=True)
class VerifiedJobInput:
    """One immutable payload, validated even when constructed by a direct consumer."""

    identity: FeedInputFacts
    specification_bytes: bytes = field(repr=False)

    def __post_init__(self):
        require_type(self.identity, FeedInputFacts, error_factory=_input_type_error)

        require_type(self.specification_bytes, bytes, error_factory=_input_type_error)

        specification_byte_length = len(self.specification_bytes)

        if not (specification_byte_length == self.identity.input_byte_length):
            specification_byte_length = Sensitive(specification_byte_length, Sensitivity.OPERATOR)
            raise JobInputRejected(t"{specification_byte_length=} should match {self.identity.input_byte_length=}")

        specification_fingerprint = "sha256:" + hashlib.sha256(self.specification_bytes).hexdigest()

        if not (specification_fingerprint == self.identity.input_fingerprint):
            raise JobInputRejected(t"{specification_fingerprint=} should match {self.identity.input_fingerprint=}")

        try:
            self.specification_bytes.decode("utf-8")
        except UnicodeDecodeError as cause:
            # A full bytes repr can quadruple the input size; identify the Job here
            # and retain the decoder's offending byte range and reason as the cause
            raise JobInputRejected(t"Cannot decode input for {self.job_ref=}") from cause

    @property
    def job_ref(self):
        return self.identity.job_ref

    @property
    def specification_text(self):
        return self.specification_bytes.decode("utf-8")


def verify_job_input(response_bytes, *, feed):
    """Reject substituted observations before returning exact original text bytes.

    Envelope whitespace/key order is immaterial; duplicate/unknown fields and
    noncanonical base64 are rejected. The source payload is never reserialized.
    """

    require_type(feed, FeedInputFacts, error_factory=_input_type_error)

    try:
        input_response = read_document(response_bytes, MAX_RESPONSE_BYTES)
    except ResponseRejected as cause:
        raise JobInputRejected("Cannot decode the Job input response.") from cause

    require_type(input_response, dict, error_factory=_input_type_error)

    response_fields = set(input_response)
    expected_fields = {"schema_id", "job_ref", "input_schema_id", "input_fingerprint", "input_byte_length", "canonical_input_base64"}

    if not (response_fields == expected_fields):
        unexpected_fields = tuple(sorted(response_fields - expected_fields))
        missing_fields = Sensitive(tuple(sorted(expected_fields - response_fields)), Sensitivity.PUBLIC)

        unexpected_field_count = Sensitive(len(unexpected_fields), Sensitivity.OPERATOR)
        raise JobInputRejected(t"{unexpected_field_count=}; {unexpected_fields=} and {missing_fields=} should be empty")

    if not ((response_schema_id := input_response["schema_id"]) == RESPONSE_SCHEMA):
        required_response_schema = Sensitive(RESPONSE_SCHEMA, Sensitivity.PUBLIC)
        raise JobInputRejected(t"{response_schema_id=} should match {required_response_schema=}")

    observed_input = FeedInputFacts(
        *(input_response[name] for name in ("job_ref", "input_schema_id", "input_fingerprint", "input_byte_length"))
    )

    for field_name in ("job_ref", "input_schema_id", "input_fingerprint", "input_byte_length"):
        observed_input_fact = getattr(observed_input, field_name)
        feed_input_fact = getattr(feed, field_name)

        if not (observed_input_fact == feed_input_fact):
            field_name = Sensitive(field_name, Sensitivity.PUBLIC)
            raise JobInputRejected(t"{field_name=}; {observed_input_fact=} should match {feed_input_fact=}")

    observed_input_base64 = input_response["canonical_input_base64"]

    require_type(observed_input_base64, str, error_factory=_input_type_error)

    base64_character_count = len(observed_input_base64)
    (min_base64_characters, max_base64_characters) = (1, 87384)

    if not (min_base64_characters <= base64_character_count <= max_base64_characters):
        base64_character_count = Sensitive(base64_character_count, Sensitivity.OPERATOR)
        min_base64_characters = Sensitive(min_base64_characters, Sensitivity.OPERATOR)
        max_base64_characters = Sensitive(max_base64_characters, Sensitivity.OPERATOR)
        raise JobInputRejected(t"{base64_character_count=} should be between {min_base64_characters=} and {max_base64_characters=}")

    try:
        specification_bytes = base64.b64decode(observed_input_base64, validate=True)
    except ValueError as cause:
        raise JobInputRejected(t"Cannot decode input for {feed.job_ref=}") from cause

    expected_input_base64 = base64.b64encode(specification_bytes).decode("ascii")

    if not (observed_input_base64 == expected_input_base64):
        base64_character_count = Sensitive(base64_character_count, Sensitivity.OPERATOR)
        raise JobInputRejected(t"Input base64 has noncanonical padding: {base64_character_count=}.")

    return VerifiedJobInput(feed, specification_bytes)
