"""Admit inert Upload observations from the selected Provider API wire contract.

Authority: nmr-api-v1 6a163b7a9cc1e2c7485b681c0b2b969c7c20e6c8,
provider/schemas/job_upload_set_read_response.v1.schema.json,
wire/upload_read_capability_response.py, wire/upload_transfer_schemas.py and
json_datetime.py. A grant is not proof of membership freshness or downloaded
bytes. The acquisition owner must check configured store origin before use.
"""

from provider_core.container_guard import require_container

require_container()

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.response_json import ResponseRejected, read_document
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.job_refs import require_job_ref
from provider_core.validation.upstream.nmr.v1.timestamps import read_timestamp

# The pinned upload membership response has this byte ceiling.
# repo-check: allow-module-constant
MEMBERSHIP_RESPONSE_BYTES = 2097152

# The pinned upload grant response has this byte ceiling.
# repo-check: allow-module-constant
GRANT_RESPONSE_BYTES = 65536


@dataclass(frozen=True, slots=True)
class UploadMember:
    upload_ref: str  # repo-check: allow-identifier-type -- API-issued Upload reference; _byte_facts checks its syntax.
    description: str = field(repr=False)
    byte_length: int
    content_hash: str | None


@dataclass(frozen=True, slots=True)
class UploadSet:
    """One observed Job membership, not an atomic freeze of later membership."""

    job_ref: str  # repo-check: allow-identifier-type -- API membership identity bound to the requested Job by read_membership.
    members: tuple[UploadMember, ...]


@dataclass(frozen=True, slots=True)
class ReadGrant:
    """Inert access data; job_ref records request context, not an echoed fact."""

    job_ref: str  # repo-check: allow-identifier-type -- Grant retains the requesting Job context; require_read_grant checks that binding.
    upload_ref: str  # repo-check: allow-identifier-type -- API-issued Upload identity bound to the requested Upload by read_grant.
    byte_length: int
    content_hash: str
    download_url: str = field(repr=False)
    capability: str = field(repr=False)
    expires_at: datetime


def require_upload_ref(upload_ref):
    require_type(upload_ref, str, error_factory=ResponseRejected.from_type_error)

    expected_pattern = r"upload:sha256:[0-9a-f]{64}"

    if not re.fullmatch(expected_pattern, upload_ref):
        expected_pattern = Sensitive(expected_pattern, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{upload_ref=} should match {expected_pattern=}")


def _fields(upload_fields, expected_fields):
    require_type(upload_fields, dict, error_factory=ResponseRejected.from_type_error)

    if not ((received_fields := set(upload_fields)) == expected_fields):
        observed_field_names = tuple(sorted(received_fields))
        unexpected_field_count = Sensitive(len(received_fields - expected_fields), Sensitivity.OPERATOR)
        required_field_names = Sensitive(tuple(sorted(expected_fields)), Sensitivity.PUBLIC)
        raise ResponseRejected(t"{unexpected_field_count=}; {observed_field_names=} should match {required_field_names=}")


def _byte_facts(upload_fields, *, pending_allowed):
    require_upload_ref(upload_fields["upload_ref"])
    upload_byte_length = upload_fields["byte_length"]

    require_type(upload_byte_length, int, error_factory=ResponseRejected.from_type_error)

    (min_upload_bytes, max_upload_bytes) = (1, 9223372036854775807)

    if not (min_upload_bytes <= upload_byte_length <= max_upload_bytes):
        min_upload_bytes = Sensitive(min_upload_bytes, Sensitivity.OPERATOR)
        max_upload_bytes = Sensitive(max_upload_bytes, Sensitivity.OPERATOR)
        raise ResponseRejected(t"Expected {min_upload_bytes=} ≤ {upload_byte_length=} ≤ {max_upload_bytes=}")

    content_hash = upload_fields["content_hash"]

    if pending_allowed and (content_hash is None):
        return

    require_type(content_hash, str, error_factory=ResponseRejected.from_type_error)

    if not re.fullmatch(r"sha256:[0-9a-f]{64}", content_hash):
        raise ResponseRejected(t"{content_hash=} should be 'sha256:' followed by 64 lowercase hexadecimal digits")


def _require_download_access(download_url, capability):
    require_type(download_url, str, error_factory=ResponseRejected.from_type_error)

    if not download_url.startswith(expected_prefix := "https://"):
        expected_prefix = Sensitive(expected_prefix, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{download_url=} should start with {expected_prefix=}")

    if not (len(download_url) <= (maximum_url_characters := 359)):
        maximum_url_characters = Sensitive(maximum_url_characters, Sensitivity.OPERATOR)
        raise ResponseRejected(t"{len(download_url)=} exceeds {maximum_url_characters=}")

    require_type(capability, str, error_factory=ResponseRejected.from_type_error)

    min_capability_characters = 1
    max_capability_characters = 2048

    if not (min_capability_characters <= len(capability) <= max_capability_characters):
        min_capability_characters = Sensitive(min_capability_characters, Sensitivity.OPERATOR)
        max_capability_characters = Sensitive(max_capability_characters, Sensitivity.OPERATOR)
        raise ResponseRejected(t"Expected {min_capability_characters=} ≤ {len(capability)=} ≤ {max_capability_characters=}")


def require_read_grant(grant, *, job_ref):
    """Admit a caller-supplied grant's facts without claiming API issuance."""
    require_job_ref(job_ref)

    require_type(grant, ReadGrant, error_factory=ResponseRejected.from_type_error)

    if not (grant.job_ref == job_ref):
        raise ResponseRejected(t"{grant.job_ref=} should match {job_ref=}")

    _byte_facts(
        {
            "upload_ref": grant.upload_ref,
            "byte_length": grant.byte_length,
            "content_hash": grant.content_hash
        },
        pending_allowed=False
    )

    _require_download_access(grant.download_url, grant.capability)

    require_type((actual_expires_at := grant.expires_at), datetime, error_factory=ResponseRejected.from_type_error)

    if not (grant.expires_at.tzinfo is not None):
        raise ResponseRejected(t"{grant.expires_at=} should include a timezone")

    utc_offset = grant.expires_at.utcoffset()
    expected_utc_offset = timedelta(0)

    if not (utc_offset == expected_utc_offset):
        raise ResponseRejected(t"{utc_offset=} should match {expected_utc_offset=}")


def read_membership(raw, *, job_ref):
    """Preserve ordered descriptions and pending hashes after exact Job binding."""
    membership_response = read_document(raw, MEMBERSHIP_RESPONSE_BYTES)

    _fields(membership_response, {"schema_id", "job_ref", "uploads"})

    expected_schema_id = "nmr.provider.job_upload_set.read.response.v1"

    if not ((membership_response["schema_id"] == expected_schema_id) and (membership_response["job_ref"] == job_ref)):
        raise ResponseRejected(
            t"{membership_response['schema_id']=} should match {expected_schema_id=}; "
            t"{membership_response['job_ref']=} should match {job_ref=}"
        )

    members = membership_response["uploads"]

    require_type(members, list, error_factory=ResponseRejected.from_type_error)

    max_upload_member_count = 64

    if not (len(members) <= max_upload_member_count):
        max_upload_member_count = Sensitive(max_upload_member_count, Sensitivity.OPERATOR)
        raise ResponseRejected(t"{len(members)=} exceeds {max_upload_member_count=}")

    upload_members = []
    max_description_characters = 4096

    for member in members:
        _fields(member, {"upload_ref", "description", "byte_length", "content_hash"})
        _byte_facts(member, pending_allowed=True)
        description = member["description"]

        require_type(description, str, error_factory=ResponseRejected.from_type_error)

        if not (len(description) <= max_description_characters):
            max_description_characters = Sensitive(max_description_characters, Sensitivity.OPERATOR)
            raise ResponseRejected(t"{len(description)=} exceeds {max_description_characters=}")

        # API descriptions forbid NUL and surrogate code points (U+D800–U+DFFF)
        for description_character in description:
            if not ((description_character != "\x00") and (not (0xD800 <= ord(description_character) <= 0xDFFF))):
                raise ResponseRejected(t"{description_character=} should be a non-NUL Unicode scalar")

        if not ((not (upload_members)) or (member["upload_ref"] > upload_members[-1].upload_ref)):
            raise ResponseRejected(t"{member['upload_ref']=} should be greater than {upload_members[-1].upload_ref=}")

        upload_members.append(UploadMember(member["upload_ref"], description, member["byte_length"], member["content_hash"]))

    return UploadSet(job_ref, tuple(upload_members))


def read_grant(raw, *, job_ref, upload_ref):
    """Bind the returned resource; access scope and byte verification follow later."""
    grant_response = read_document(raw, GRANT_RESPONSE_BYTES)

    _fields(
        grant_response,
        {"schema_id", "upload_ref", "method", "download_url", "byte_length", "content_hash", "capability", "expires_at"}
    )

    expected_schema_id = "nmr.upload.read_capability.response.v1"

    if not ((grant_response["schema_id"] == expected_schema_id) and (grant_response["upload_ref"] == upload_ref)):
        raise ResponseRejected(
            t"{grant_response['schema_id']=} should match {expected_schema_id=}; "
            t"{grant_response['upload_ref']=} should match {upload_ref=}"
        )

    expected_method = "GET"

    if not (grant_response["method"] == expected_method):
        expected_method = Sensitive(expected_method, Sensitivity.PUBLIC)
        raise ResponseRejected(t"{grant_response['method']=} should match {expected_method=}")

    _byte_facts(grant_response, pending_allowed=False)
    download_url = grant_response["download_url"]
    capability = grant_response["capability"]

    _require_download_access(download_url, capability)

    return ReadGrant(
        job_ref,
        upload_ref,
        grant_response["byte_length"],
        grant_response["content_hash"],
        download_url,
        capability,
        read_timestamp(grant_response["expires_at"])
    )
