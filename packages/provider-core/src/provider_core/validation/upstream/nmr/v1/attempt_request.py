"""Admit Attempt inputs and retained requests without reconstructing sent bytes.

Authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
nmr_api/provider/schemas/execution_attempt_{start,progress,complete,fail}_request.v1.schema.json,
security/analysis_kind_refs.py and wire/schemas/nmr/. The lifecycle owner retains
the exact body before first dispatch. This module neither generates keys nor
stores request state.
"""

from provider_core.container_guard import require_container

require_container()

import re
from base64 import b64decode, b64encode

from provider_core.validation.upstream.nmr.v1.attempt_response import require_attempt_ref
from provider_core.response_json import read_document
from provider_core.validation.upstream.nmr.v1.job_refs import require_job_ref
from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.validation.errors import ValueRejected
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.failure_diagnostic import require_failure_diagnostic


# The retained COMPLETE request body ceiling also bounds delivery IPC intake
# repo-check: allow-module-constant
MAX_COMPLETE_REQUEST_BYTES = 2097152

# A terminal reservation must also fit the largest supported FAIL request.
# repo-check: allow-module-constant
MAX_FAIL_REQUEST_BYTES = 16384

# Pinned v1 failure_message/result_schema_id maxLength; projection and admission
# share this authority instead of maintaining separate text-size policies.
# repo-check: allow-module-constant
MAX_OUTCOME_TEXT_CHARACTERS = 1024


def require_provider_attempt_key(provider_attempt_key):
    require_type(provider_attempt_key, str)

    key_character_count = len(provider_attempt_key)

    if not (key_character_count <= (max_key_characters := 128)):
        key_character_count = Sensitive(key_character_count, Sensitivity.OPERATOR)
        max_key_characters = Sensitive(max_key_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{key_character_count=} should be at most {max_key_characters=}")

    if not re.fullmatch((expected_pattern := r"[A-Za-z0-9._:-]+"), provider_attempt_key):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)

        raise ValueRejected(t"{provider_attempt_key=} should match {expected_pattern=}")


def require_start_inputs(job_ref, provider_attempt_key):
    """Admit explicit start facts before the adapter encodes them."""

    require_job_ref(job_ref)
    require_provider_attempt_key(provider_attempt_key)


def require_start_body(body, *, job_ref):
    """Check retained content; never replace it with a newly serialized document."""

    start_request = read_document(body, 4096)

    require_type(start_request, dict)

    start_request_fields = set(start_request)
    expected_fields = {"schema_id", "job_ref", "provider_attempt_key"}

    if not (start_request_fields == expected_fields):
        observed_field_names = tuple(sorted(start_request_fields))
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)

        raise ValueRejected(t"{observed_field_names=} should match {required_field_names=}")

    expected_schema_id = "nmr.provider.execution_attempt_start_request.v1"

    if not ((retained_schema_id := start_request["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)

        raise ValueRejected(t"{retained_schema_id=} should match {expected_schema_id=}")

    if not ((retained_job_ref := start_request["job_ref"]) == job_ref):
        raise ValueRejected(t"{retained_job_ref=} should match {job_ref=}")

    require_provider_attempt_key(start_request["provider_attempt_key"])


def require_analysis_kind(analysis_kind_ref):
    require_type(analysis_kind_ref, str)

    analysis_kind_character_count = len(analysis_kind_ref)

    if not (analysis_kind_character_count <= (max_analysis_kind_characters := 128)):
        analysis_kind_character_count = Sensitive(analysis_kind_character_count, Sensitivity.OPERATOR)
        max_analysis_kind_characters = Sensitive(max_analysis_kind_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{analysis_kind_character_count=} should be at most {max_analysis_kind_characters=}")

    if not re.fullmatch((expected_pattern := r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"), analysis_kind_ref):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)

        raise ValueRejected(t"{analysis_kind_ref=} should match {expected_pattern=}")


def require_progress_inputs(phase, condition_code):
    """Admit the caller's current phase and optional public condition code.

    Pinned API provider/schemas/execution_attempt_progress_request.v1.schema.json.
    Composition must supply a public condition code, never derive one from raw
    exception/input/endpoint text. Grammar checks cannot establish that provenance.
    """

    if not (phase in ("preparing", "running")):
        raise ValueRejected(t"{phase=} should be 'preparing' or 'running'")

    if condition_code is not None:
        require_type(condition_code, str)

        condition_code_length = len(condition_code)

        if not (condition_code_length <= (max_condition_code_characters := 128)):
            condition_code_length = Sensitive(condition_code_length, Sensitivity.OPERATOR)
            max_condition_code_characters = Sensitive(max_condition_code_characters, Sensitivity.PUBLIC)

            raise ValueRejected(t"{condition_code_length=} should be at most {max_condition_code_characters=}")

        if not re.fullmatch((expected_pattern := r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"), condition_code):
            expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)

            raise ValueRejected(t"{condition_code=} should match {expected_pattern=}")


def require_provider_ref(provider_ref):
    require_type(provider_ref, str)

    provider_ref_character_count = len(provider_ref)

    if not (provider_ref_character_count <= (max_provider_ref_characters := 128)):
        provider_ref_character_count = Sensitive(provider_ref_character_count, Sensitivity.OPERATOR)
        max_provider_ref_characters = Sensitive(max_provider_ref_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{provider_ref_character_count=} should be at most {max_provider_ref_characters=}")

    if not re.fullmatch((expected_pattern := r"provider:[A-Za-z0-9_.-]+"), provider_ref):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)

        raise ValueRejected(t"{provider_ref=} should match {expected_pattern=}")


def _require_outcome_text(outcome_text, field_name):
    """Admit the v1 result-schema and failure-message Unicode scalar profile."""

    require_type(outcome_text, str)

    scalar_character_count = len(outcome_text)
    (min_scalar_characters, max_scalar_characters) = (1, MAX_OUTCOME_TEXT_CHARACTERS)

    if not (min_scalar_characters <= scalar_character_count <= max_scalar_characters):
        field_name = Sensitive(field_name, Sensitivity.PUBLIC)
        scalar_character_count = Sensitive(scalar_character_count, Sensitivity.OPERATOR)
        min_scalar_characters = Sensitive(min_scalar_characters, Sensitivity.PUBLIC)
        max_scalar_characters = Sensitive(max_scalar_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{field_name=}; {scalar_character_count=} should be between {min_scalar_characters=} and {max_scalar_characters=}")

    if not all(((character != "\x00") and (not (0xD800 <= ord(character) <= 0xDFFF))) for character in outcome_text):
        field_name = Sensitive(field_name, Sensitivity.PUBLIC)

        raise ValueRejected(t"{field_name=}; {outcome_text=} should not contain NUL or surrogate code points")


def require_failure_code(failure_code):
    """Require 1–128 ASCII characters, starting with a lowercase letter.

    Allow lowercase letters and digits, with single underscores between segments.
    """
    require_type(failure_code, str)

    failure_code_character_count = len(failure_code)

    if not (failure_code_character_count <= (max_failure_code_characters := 128)):
        failure_code_character_count = Sensitive(failure_code_character_count, Sensitivity.OPERATOR)
        max_failure_code_characters = Sensitive(max_failure_code_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{failure_code_character_count=} should be at most {max_failure_code_characters=}")

    if not re.fullmatch((expected_pattern := r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"), failure_code):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)

        raise ValueRejected(t"{failure_code=} should match {expected_pattern=}")


def require_complete_inputs(execution_attempt_ref, result_schema_id, result):
    """Admit the result's wire representation without interpreting its science.

    Authority: pinned provider/schemas/execution_attempt_complete_request.v1.schema.json
    and operations/canonical_content.py. Core does not interpret scientific content.
    """
    require_attempt_ref(execution_attempt_ref)
    _require_outcome_text(result_schema_id, "result schema identity")

    require_type(result, bytes)

    result_byte_length = len(result)
    (min_result_bytes, max_result_bytes) = (1, 786432)

    if not (min_result_bytes <= result_byte_length <= max_result_bytes):
        result_byte_length = Sensitive(result_byte_length, Sensitivity.OPERATOR)
        min_result_bytes = Sensitive(min_result_bytes, Sensitivity.PUBLIC)
        max_result_bytes = Sensitive(max_result_bytes, Sensitivity.PUBLIC)

        raise ValueRejected(t"{result_byte_length=} should be between {min_result_bytes=} and {max_result_bytes=}")


def require_fail_inputs(execution_attempt_ref, failure_code, failure_message):
    """Admit the consumer's publishable explanation without truncation or cleanup.

    Pinned provider/schemas/execution_attempt_fail_request.v1.schema.json allows
    useful producer explanations. Composition must protect credentials/confidential
    material before this call; text-shape validation is not secret detection.
    """
    require_attempt_ref(execution_attempt_ref)
    require_failure_code(failure_code)
    _require_outcome_text(failure_message, "failure message")


def _outcome_document(body, operation, maximum_request_bytes, execution_attempt_ref, fields, *, optional_fields=()):
    outcome_request = read_document(body, maximum_request_bytes)

    require_type(outcome_request, dict)

    outcome_request_fields = set(outcome_request)
    expected_fields = {"schema_id", "execution_attempt_ref", *fields}

    if not (expected_fields <= outcome_request_fields <= (expected_fields | set(optional_fields))):
        observed_field_names = tuple(sorted(outcome_request_fields))
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)

        raise ValueRejected(t"{observed_field_names=} should match {required_field_names=}")

    expected_schema_id = f"nmr.provider.execution_attempt_{operation}_request.v1"  # machine-string: request schema validation requires this exact NMR identifier

    if not ((retained_schema_id := outcome_request["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)

        raise ValueRejected(t"{retained_schema_id=} should match {expected_schema_id=}")

    if not ((retained_execution_attempt_ref := outcome_request["execution_attempt_ref"]) == execution_attempt_ref):
        raise ValueRejected(t"{retained_execution_attempt_ref=} should match {execution_attempt_ref=}")

    return outcome_request


def read_complete_body(body, *, execution_attempt_ref):
    """Validate retained completion without changing the bytes to be sent."""

    completion_request = _outcome_document(
        body,
        "complete",
        MAX_COMPLETE_REQUEST_BYTES,
        execution_attempt_ref,
        ("result_schema_id", "canonical_result_base64"),
    )

    _require_outcome_text(completion_request["result_schema_id"], "result schema identity")
    retained_result_base64 = completion_request["canonical_result_base64"]

    require_type(retained_result_base64, str)

    retained_base64_character_count = len(retained_result_base64)
    (min_base64_characters, max_base64_characters) = (1, 1048576)

    if not (min_base64_characters <= retained_base64_character_count <= max_base64_characters):
        retained_base64_character_count = Sensitive(retained_base64_character_count, Sensitivity.OPERATOR)
        min_base64_characters = Sensitive(min_base64_characters, Sensitivity.PUBLIC)
        max_base64_characters = Sensitive(max_base64_characters, Sensitivity.PUBLIC)

        raise ValueRejected(t"{retained_base64_character_count=} should be between {min_base64_characters=} and {max_base64_characters=}")

    canonical_result_bytes = b64decode(retained_result_base64, validate=True)
    expected_result_base64 = b64encode(canonical_result_bytes).decode("ascii")

    if not (retained_result_base64 == expected_result_base64):
        retained_base64_character_count = Sensitive(retained_base64_character_count, Sensitivity.OPERATOR)

        raise ValueRejected(t"Result base64 has noncanonical padding: {retained_base64_character_count=}.")

    result_byte_length = len(canonical_result_bytes)
    (min_result_bytes, max_result_bytes) = (1, 786432)

    if not (min_result_bytes <= result_byte_length <= max_result_bytes):
        result_byte_length = Sensitive(result_byte_length, Sensitivity.OPERATOR)
        min_result_bytes = Sensitive(min_result_bytes, Sensitivity.PUBLIC)
        max_result_bytes = Sensitive(max_result_bytes, Sensitivity.PUBLIC)

        raise ValueRejected(t"{result_byte_length=} should be between {min_result_bytes=} and {max_result_bytes=}")

    return (completion_request["result_schema_id"], canonical_result_bytes)


def read_fail_body(body, *, execution_attempt_ref):
    """Admit exact public failure facts; do not normalize their text."""

    failure_request = _outcome_document(
        body,
        "fail",
        MAX_FAIL_REQUEST_BYTES,
        execution_attempt_ref,
        ("failure_code", "failure_message"),
        optional_fields=("failure_diagnostic",),
    )

    require_failure_code(failure_request["failure_code"])
    _require_outcome_text(failure_request["failure_message"], "failure message")

    diagnostic = failure_request.get("failure_diagnostic")

    if diagnostic is not None:
        require_failure_diagnostic(diagnostic)

    return (failure_request["failure_code"], failure_request["failure_message"], diagnostic)
