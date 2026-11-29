"""Admit lifecycle observations without inferring work or publication history.

Wire authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
nmr_api/provider/routes.py and provider/schemas/
execution_attempt_{read,start,progress,complete,fail}_response.v1.schema.json.
Readback contains no terminal content; exact terminal resend, implemented by
the publication owner, must establish whether retained outcome bytes committed.
"""

from provider_core.container_guard import require_container

require_container()

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256

from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.response_json import ResponseRejected, read_document
from provider_core.validation.upstream.nmr.v1.timestamps import read_timestamp
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.failure_diagnostic import canonical_diagnostic, require_failure_diagnostic

# The pinned Attempt response has this wire byte ceiling.
# repo-check: allow-module-constant
ATTEMPT_RESPONSE_BYTES = 65536

# The pinned API owns this closed Job state vocabulary.
# repo-check: allow-module-constant
JOB_STATES = frozenset({"open", "closed", "cancelled"})

# The pinned API returns these Attempt states on both read and start
# repo-check: allow-module-constant
ATTEMPT_STATES = ("in_progress", "succeeded", "failed", "expired")


@dataclass(frozen=True, slots=True)
class AttemptObservation:
    """Independent point-in-time states, not permission to start or repeat work."""

    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the requested Attempt by read_attempt.
    job_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the requested Job by read_attempt.
    state: str
    job_state: str


@dataclass(frozen=True, slots=True)
class AttemptAdmission:
    """Confirmed start identity and snapshot; not proof of local execution entry."""

    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API-issued Attempt reference; read_start checks its syntax with require_attempt_ref.
    job_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the expected Job by read_start.
    analysis_kind_ref: str  # repo-check: allow-identifier-type -- API offering name bound to the expected offering by read_start.
    provider_ref: str  # repo-check: allow-identifier-type -- API principal bound to the expected provider by read_start.
    state: str
    started_at: datetime
    replayed: bool


@dataclass(frozen=True, slots=True)
class AttemptProgress:
    """Accepted observation and original time, not a heartbeat or execution proof."""

    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the requested Attempt by read_progress.
    phase: str
    condition_code: str | None
    updated_at: datetime


def attempt_is_in_progress(attempt: AttemptObservation | AttemptAdmission) -> bool:
    """Read the API state without granting local execution or replay permission."""

    return attempt.state == "in_progress"


def observation_revokes_execution(observation: AttemptObservation) -> bool:
    """Recognize expiry or cancellation without claiming local work has stopped."""

    return (observation.state == "expired") or (attempt_is_in_progress(observation) and (observation.job_state == "cancelled"))


def require_start_timestamp(started_at: datetime) -> None:
    """Admit a retained admission timestamp before encoding it as canonical UTC."""

    require_type(started_at, datetime)

    started_at_utc_offset = started_at.utcoffset()
    expected_utc_offset = timedelta(0)

    if not (started_at_utc_offset == expected_utc_offset):
        raise ValueError(f"{started_at_utc_offset=} should equal {expected_utc_offset=}")


def require_attempt_ref(execution_attempt_ref):
    require_type(execution_attempt_ref, str)

    if not re.fullmatch((expected_pattern := r"execution_attempt:sha256:[0-9a-f]{64}"), execution_attempt_ref):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{execution_attempt_ref=} should match {expected_pattern=}")


def read_attempt(raw, *, execution_attempt_ref, job_ref):
    attempt_response = read_document(raw, ATTEMPT_RESPONSE_BYTES)

    require_type(attempt_response, dict, error_factory=ResponseRejected.from_type_error)

    response_fields = set(attempt_response)
    expected_fields = {"schema_id", "execution_attempt_ref", "job_ref", "state", "job_state"}

    if not (response_fields == expected_fields):
        unexpected_fields = tuple(sorted(response_fields - expected_fields))
        missing_fields = Sensitive(tuple(sorted(expected_fields - response_fields)), Sensitivity.PUBLIC)

        unexpected_field_count = Sensitive(len(unexpected_fields), Sensitivity.OPERATOR)
        raise ResponseRejected(t"{unexpected_field_count=}; {unexpected_fields=} and {missing_fields=} should be empty")

    expected_schema_id = "nmr.provider.execution_attempt_read_response.v1"

    if not ((response_schema_id := attempt_response["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{response_schema_id=} should match {expected_schema_id=}")

    if not ((observed_execution_attempt_ref := attempt_response["execution_attempt_ref"]) == execution_attempt_ref):
        raise ResponseRejected(t"{observed_execution_attempt_ref=} should match {execution_attempt_ref=}")

    if not ((observed_job_ref := attempt_response["job_ref"]) == job_ref):
        raise ResponseRejected(t"{observed_job_ref=} should match {job_ref=}")

    if not ((observed_attempt_state := attempt_response["state"]) in ATTEMPT_STATES):
        allowed_attempt_states = Sensitive(ATTEMPT_STATES, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{observed_attempt_state=} should be one of {allowed_attempt_states=}")

    require_type((observed_job_state := attempt_response["job_state"]), str, error_factory=ResponseRejected.from_type_error)

    if not (observed_job_state in JOB_STATES):
        allowed_job_states = Sensitive(tuple(sorted(JOB_STATES)), Sensitivity.PUBLIC)
        raise ResponseRejected(t"{observed_job_state=} should be one of {allowed_job_states=}")

    return AttemptObservation(execution_attempt_ref, job_ref, observed_attempt_state, observed_job_state)


def read_start(raw, *, job_ref, analysis_kind_ref, provider_ref):
    """Bind admission to expected catalog identities, including terminal replays.

    Exact wire authority: the pinned API's provider/schemas/
    execution_attempt_start_response.v1.schema.json. Provider identity is checked
    against composition's expectation, never inferred from a credential key name.
    """

    start_response = read_document(raw, ATTEMPT_RESPONSE_BYTES)

    require_type(start_response, dict, error_factory=ResponseRejected.from_type_error)

    response_fields = set(start_response)

    expected_fields = {
        "schema_id",
        "execution_attempt_ref",
        "job_ref",
        "analysis_kind_ref",
        "provider_ref",
        "state",
        "started_at",
        "replayed",
    }

    if not (response_fields == expected_fields):
        unexpected_fields = tuple(sorted(response_fields - expected_fields))
        missing_fields = Sensitive(tuple(sorted(expected_fields - response_fields)), Sensitivity.PUBLIC)

        unexpected_field_count = Sensitive(len(unexpected_fields), Sensitivity.OPERATOR)
        raise ResponseRejected(t"{unexpected_field_count=}; {unexpected_fields=} and {missing_fields=} should be empty")

    expected_schema_id = "nmr.provider.execution_attempt_start_response.v1"

    if not ((response_schema_id := start_response["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{response_schema_id=} should match {expected_schema_id=}")

    if not ((admitted_job_ref := start_response["job_ref"]) == job_ref):
        raise ResponseRejected(t"{admitted_job_ref=} should match {job_ref=}")

    if not ((admitted_analysis_kind_ref := start_response["analysis_kind_ref"]) == analysis_kind_ref):
        raise ResponseRejected(t"{admitted_analysis_kind_ref=} should match {analysis_kind_ref=}")

    if not ((admitted_provider_ref := start_response["provider_ref"]) == provider_ref):
        raise ResponseRejected(t"{admitted_provider_ref=} should match {provider_ref=}")

    try:
        require_attempt_ref(start_response["execution_attempt_ref"])
    except (TypeError, ValueError) as cause:
        raise ResponseRejected("Cannot admit the started execution_attempt_ref.") from cause

    if not ((admitted_attempt_state := start_response["state"]) in ATTEMPT_STATES):
        allowed_attempt_states = Sensitive(ATTEMPT_STATES, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{admitted_attempt_state=} should be one of {allowed_attempt_states=}")

    require_type((start_replayed := start_response["replayed"]), bool, error_factory=ResponseRejected.from_type_error)

    started_at = read_timestamp(start_response["started_at"])

    return AttemptAdmission(
        start_response["execution_attempt_ref"],
        job_ref,
        analysis_kind_ref,
        provider_ref,
        admitted_attempt_state,
        started_at,
        start_replayed,
    )


def read_progress(raw, *, execution_attempt_ref, phase, condition_code):
    """Bind the acknowledged snapshot to the requested observation.

    Pinned API provider/schemas/execution_attempt_progress_response.v1.schema.json.
    Repeating stored facts may succeed after terminalization; updated_at remains
    their original observation time, not proof of continuing work or availability.
    """

    progress_response = read_document(raw, ATTEMPT_RESPONSE_BYTES)

    require_type(progress_response, dict, error_factory=ResponseRejected.from_type_error)

    response_fields = set(progress_response)

    expected_fields = {
        "schema_id",
        "execution_attempt_ref",
        "phase",
        "condition_code",
        "updated_at",
    }

    if not (response_fields == expected_fields):
        unexpected_fields = tuple(sorted(response_fields - expected_fields))
        missing_fields = Sensitive(tuple(sorted(expected_fields - response_fields)), Sensitivity.PUBLIC)

        unexpected_field_count = Sensitive(len(unexpected_fields), Sensitivity.OPERATOR)
        raise ResponseRejected(t"{unexpected_field_count=}; {unexpected_fields=} and {missing_fields=} should be empty")

    expected_schema_id = "nmr.provider.execution_attempt_progress_response.v1"

    if not ((response_schema_id := progress_response["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{response_schema_id=} should match {expected_schema_id=}")

    if not ((acknowledged_execution_attempt_ref := progress_response["execution_attempt_ref"]) == execution_attempt_ref):
        raise ResponseRejected(t"{acknowledged_execution_attempt_ref=} should match {execution_attempt_ref=}")

    if not ((acknowledged_phase := progress_response["phase"]) == phase):
        raise ResponseRejected(t"{acknowledged_phase=} should match {phase=}")

    if not ((acknowledged_condition_code := progress_response["condition_code"]) == condition_code):
        raise ResponseRejected(t"{acknowledged_condition_code=} should match {condition_code=}")

    return AttemptProgress(execution_attempt_ref, phase, condition_code, read_timestamp(progress_response["updated_at"]))


@dataclass(frozen=True, slots=True)
class AttemptCompletion:
    """Acknowledgement bound to the retained result, not merely terminal state."""

    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the requested Attempt by _outcome_response.
    analysis_result_ref: str  # repo-check: allow-identifier-type -- API-issued result reference; read_complete checks its syntax.
    result_schema_id: str = field(repr=False)
    result_fingerprint: str
    result_byte_length: int
    committed_at: datetime
    replayed: bool


@dataclass(frozen=True, slots=True)
class AttemptFailure:
    """Acknowledgement bound to exact published failure facts."""

    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API receipt identity bound to the requested Attempt by _outcome_response.
    failure_code: str
    failure_message: str = field(repr=False)
    committed_at: datetime
    replayed: bool
    failure_diagnostic: bytes | None = field(default=None, repr=False)


def _outcome_response(raw, operation, execution_attempt_ref, fields):
    # Authority: pinned provider/schemas/execution_attempt_{complete,fail}_response.v1.schema.json.
    outcome_response = read_document(raw, ATTEMPT_RESPONSE_BYTES)

    require_type(outcome_response, dict, error_factory=ResponseRejected.from_type_error)

    response_fields = set(outcome_response)
    expected_fields = {"schema_id", "execution_attempt_ref", "committed_at", "replayed", *fields}

    if not (response_fields == expected_fields):
        unexpected_fields = tuple(sorted(response_fields - expected_fields))
        missing_fields = Sensitive(tuple(sorted(expected_fields - response_fields)), Sensitivity.PUBLIC)

        unexpected_field_count = Sensitive(len(unexpected_fields), Sensitivity.OPERATOR)
        raise ResponseRejected(t"{unexpected_field_count=}; {unexpected_fields=} and {missing_fields=} should be empty")

    expected_schema_id = f"nmr.provider.execution_attempt_{operation}_response.v1"  # machine-string: response schema validation requires this exact NMR identifier

    if not ((response_schema_id := outcome_response["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{response_schema_id=} should match {expected_schema_id=}")

    if not ((acknowledged_execution_attempt_ref := outcome_response["execution_attempt_ref"]) == execution_attempt_ref):
        raise ResponseRejected(t"{acknowledged_execution_attempt_ref=} should match {execution_attempt_ref=}")

    require_type((outcome_replayed := outcome_response["replayed"]), bool, error_factory=ResponseRejected.from_type_error)

    return outcome_response


def read_complete(raw, *, execution_attempt_ref, result_schema_id, result):
    completion_response = _outcome_response(
        raw,
        "complete",
        execution_attempt_ref,
        ("analysis_result_ref", "result_schema_id", "result_fingerprint", "result_byte_length"),
    )

    result_fingerprint = "sha256:" + sha256(result).hexdigest()
    submitted_result_byte_length = len(result)

    if not ((acknowledged_result_schema_id := completion_response["result_schema_id"]) == result_schema_id):
        raise ResponseRejected(t"{acknowledged_result_schema_id=} should match {result_schema_id=}")

    if not ((acknowledged_result_fingerprint := completion_response["result_fingerprint"]) == result_fingerprint):
        raise ResponseRejected(t"{acknowledged_result_fingerprint=} should match {result_fingerprint=}")

    require_type((acknowledged_result_byte_length := completion_response["result_byte_length"]), int, error_factory=ResponseRejected.from_type_error)

    if not (acknowledged_result_byte_length == submitted_result_byte_length):
        submitted_result_byte_length = Sensitive(submitted_result_byte_length, Sensitivity.OPERATOR)
        raise ResponseRejected(t"{acknowledged_result_byte_length=} should match {submitted_result_byte_length=}")

    analysis_result_ref = completion_response["analysis_result_ref"]

    require_type(analysis_result_ref, str, error_factory=ResponseRejected.from_type_error)

    if not re.fullmatch((expected_pattern := r"analysis_result:sha256:[0-9a-f]{64}"), analysis_result_ref):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{analysis_result_ref=} should match {expected_pattern=}")

    return AttemptCompletion(
        execution_attempt_ref,
        analysis_result_ref,
        result_schema_id,
        result_fingerprint,
        submitted_result_byte_length,
        read_timestamp(completion_response["committed_at"]),
        completion_response["replayed"],
    )


def read_fail(raw, *, execution_attempt_ref, failure_code, failure_message, failure_diagnostic=None):
    fields = ("failure_code", "failure_message") if failure_diagnostic is None else ("failure_code", "failure_message", "failure_diagnostic")
    failure_response = _outcome_response(raw, "fail", execution_attempt_ref, fields)

    if not ((acknowledged_failure_code := failure_response["failure_code"]) == failure_code):
        raise ResponseRejected(t"{acknowledged_failure_code=} should match {failure_code=}")

    if not ((acknowledged_failure_message := failure_response["failure_message"]) == failure_message):
        raise ResponseRejected(t"{acknowledged_failure_message=} should match {failure_message=}")

    encoded_diagnostic = None
    if failure_diagnostic is not None:
        require_failure_diagnostic(failure_response["failure_diagnostic"])
        encoded_diagnostic = canonical_diagnostic(failure_diagnostic)
        if canonical_diagnostic(failure_response["failure_diagnostic"]) != encoded_diagnostic:
            raise ResponseRejected("API acknowledged a different structured failure diagnostic")

    return AttemptFailure(
        execution_attempt_ref,
        failure_code,
        failure_message,
        read_timestamp(failure_response["committed_at"]),
        failure_response["replayed"],
        encoded_diagnostic,
    )
