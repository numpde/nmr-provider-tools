"""Decode bounded JSON before schema-specific admission.

Callers own schema, identity and timestamp admission. This shared decoder rejects
ambiguous JSON before API, Chat, credential or local IPC facts are interpreted.
"""

from provider_core.container_guard import require_container

require_container()

import json
from string.templatelib import Template
from typing import LiteralString

from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, sensitivity

from provider_core.tools import duplicate_json_fields
from provider_core.type_requirements import require_type


class ResponseRejected(DiagnosticError, ValueError):
    """Wire admission failure with the original decoder or validator as its cause."""

    def __init__(self, message: Template | LiteralString):
        # Wire values are unreviewed even when decoding occurs inside an INPUT
        # operation. A validator explicitly labels only its own approved facts.
        with sensitivity(Sensitivity.EXTERNAL):
            super().__init__(message)


def response_type_error(diagnostic: str) -> ResponseRejected:
    """Adapt the shared type checker's code-expression/type explanation.

    This callback receives helper-owned type evidence, never the response value.
    It is operator detail rather than authored public message text.
    """
    response_type_mismatch = Sensitive(diagnostic, Sensitivity.OPERATOR)
    return ResponseRejected(t"{response_type_mismatch=}")


def _unique_fields(field_pairs):
    if not ((duplicate_fields := duplicate_json_fields(field_pairs)) == {}):
        duplicate_field_count = Sensitive(len(duplicate_fields), Sensitivity.OPERATOR)
        duplicate_field_names = tuple(duplicate_fields)
        raise ResponseRejected(t"{duplicate_field_count=}; {duplicate_field_names=} should be empty")

    return dict(field_pairs)


def _reject_constant(nonfinite_token):
    raise ResponseRejected(t"{nonfinite_token=} should be a finite JSON number")


def read_document(response_bytes, maximum_bytes):
    require_type(response_bytes, bytes, error_factory=response_type_error)

    response_byte_length = len(response_bytes)

    if not (response_byte_length <= maximum_bytes):
        received_response_bytes = Sensitive(response_byte_length, Sensitivity.OPERATOR)
        allowed_response_bytes = Sensitive(maximum_bytes, Sensitivity.OPERATOR)
        raise ResponseRejected(t"{received_response_bytes=} exceeds {allowed_response_bytes=}")

    try:
        return json.loads(response_bytes.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except ResponseRejected:
        raise
    except UnicodeDecodeError as cause:
        raise ResponseRejected("response_bytes should be UTF-8") from cause
    except json.JSONDecodeError as cause:
        raise ResponseRejected("response_bytes should encode JSON") from cause
    except RecursionError as cause:
        raise ResponseRejected("JSON nesting should fit the decoder's recursion limit") from cause
    except ValueError as cause:
        raise ResponseRejected("Cannot decode response_bytes") from cause
