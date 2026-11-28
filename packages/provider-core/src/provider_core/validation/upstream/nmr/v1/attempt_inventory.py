"""Admit one live in-progress Attempt page, without claiming or resuming work.

Authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
provider/routes.py:350-365, provider/execution_attempts_list_request.py,
provider/schemas/execution_attempts_list_response.v1.schema.json and
operations/provider_execution_attempt_list_service.py:38-108. The authenticated
provider principal owns the view across analysis kinds, filtered to visible Jobs.
A page is no atomic
traversal snapshot; absence does not establish historical absence or completion.
"""

from provider_core.container_guard import require_container

require_container()

from dataclasses import dataclass, field
from datetime import datetime

from provider_core.validation.upstream.nmr.v1.attempt_request import require_analysis_kind, require_provider_attempt_key
from provider_core.validation.upstream.nmr.v1.attempt_response import ATTEMPT_RESPONSE_BYTES, require_attempt_ref
from provider_core.validation.upstream.nmr.v1.paging import MAX_PAGE_ITEMS, require_cursor
from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.response_json import ResponseRejected, read_document
from provider_core.validation.upstream.nmr.v1.timestamps import read_timestamp
from provider_core.validation.upstream.nmr.v1.job_refs import require_job_ref
from provider_core.type_requirements import require_type


@dataclass(frozen=True, slots=True)
class InventoryAttempt:
    analysis_kind_ref: str  # repo-check: allow-identifier-type -- API offering name; _read_attempt checks its syntax with require_analysis_kind.
    execution_attempt_ref: str  # repo-check: allow-identifier-type -- API-issued Attempt reference; _read_attempt checks its syntax with require_attempt_ref.
    job_ref: str  # repo-check: allow-identifier-type -- API-issued Job reference; _read_attempt checks its syntax with require_job_ref.
    provider_attempt_key: str = field(repr=False)
    state: str
    started_at: datetime


@dataclass(frozen=True, slots=True)
class AttemptInventoryPage:
    attempts: tuple[InventoryAttempt, ...]
    next_cursor: str | None = field(repr=False)


def require_inventory_state(state):
    """Admit the API's sole supported live inventory state."""

    if not (state == "in_progress"):
        raise ValueError(f"{state=} should be 'in_progress'")


def read_attempt_inventory(raw, *, limit):
    """Admit all rows before exposing a page; preserve the server's ordering."""
    inventory_response = read_document(raw, ATTEMPT_RESPONSE_BYTES)

    require_type(inventory_response, dict, error_factory=ResponseRejected.from_type_error)

    response_fields = set(inventory_response)
    expected_fields = {"schema_id", "attempts", "next_cursor"}

    if not (response_fields == expected_fields):
        observed_field_names = tuple(sorted(response_fields))
        unexpected_field_count = Sensitive(len(response_fields - expected_fields), Sensitivity.OPERATOR)
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)
        raise ResponseRejected(t"{unexpected_field_count=}; {observed_field_names=} should match {required_field_names=}")

    expected_schema_id = "nmr.provider.execution_attempts.list.response.v1"

    if not ((response_schema_id := inventory_response["schema_id"]) == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{response_schema_id=} should match {expected_schema_id=}")

    attempts = inventory_response["attempts"]

    require_type(attempts, list, error_factory=ResponseRejected.from_type_error)

    attempt_count = len(attempts)

    if not (attempt_count <= MAX_PAGE_ITEMS):
        attempt_count = Sensitive(attempt_count, Sensitivity.OPERATOR)
        maximum_page_items = Sensitive(MAX_PAGE_ITEMS, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{attempt_count=} should be at most {maximum_page_items=}")

    if not (attempt_count <= limit):
        attempt_count = Sensitive(attempt_count, Sensitivity.OPERATOR)
        limit = Sensitive(limit, Sensitivity.OPERATOR)
        raise ResponseRejected(t"{attempt_count=} should be at most {limit=}")

    try:
        require_cursor(inventory_response["next_cursor"])
    except (TypeError, ValueError) as cause:
        raise ResponseRejected("Cannot admit the Attempt inventory cursor.") from cause

    # repo-check: allow-tuple-generator -- The admitted AttemptPage retains an immutable ordered collection.
    return AttemptInventoryPage(tuple(_read_attempt(attempt) for attempt in attempts), inventory_response["next_cursor"])


def _read_attempt(attempt):
    require_type(attempt, dict, error_factory=ResponseRejected.from_type_error)

    attempt_fields = set(attempt)

    expected_fields = {
        "analysis_kind_ref",
        "execution_attempt_ref",
        "job_ref",
        "provider_attempt_key",
        "state",
        "started_at",
    }

    if not (attempt_fields == expected_fields):
        observed_field_names = tuple(sorted(attempt_fields))
        unexpected_field_count = Sensitive(len(attempt_fields - expected_fields), Sensitivity.OPERATOR)
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)
        raise ResponseRejected(t"{unexpected_field_count=}; {observed_field_names=} should match {required_field_names=}")

    try:
        require_analysis_kind(attempt["analysis_kind_ref"])
        require_attempt_ref(attempt["execution_attempt_ref"])
        require_job_ref(attempt["job_ref"])
        require_provider_attempt_key(attempt["provider_attempt_key"])
    except (TypeError, ValueError) as cause:
        raise ResponseRejected("Cannot admit the inventory Attempt identity.") from cause

    if not ((inventory_attempt_state := attempt["state"]) == "in_progress"):
        raise ResponseRejected(t"{inventory_attempt_state=} should be 'in_progress'")

    return InventoryAttempt(
        attempt["analysis_kind_ref"],
        attempt["execution_attempt_ref"],
        attempt["job_ref"],
        attempt["provider_attempt_key"],
        attempt["state"],
        read_timestamp(attempt["started_at"])
    )
