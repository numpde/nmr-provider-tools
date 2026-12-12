"""Typed, bounded payload adapters for scientific contribution calls.

The shared layer owns bytes and structural JSON admission. Contributions own the
portable dataclasses and the scientific meaning of their fields.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import json
import reprlib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from enum import auto
from functools import cache

from typing import (
    Any,
    Protocol,
    get_origin,
    get_type_hints,
    runtime_checkable,
)

from pydantic import ValidationError
from nmr_diagnostics import DiagnosticSnapshot, Sensitivity, render, sensitivity, snapshot

from provider_core._json_schema import _adapter, dataclass_json_schema
from provider_core.diagnostic_text import redact_credential_fields
from provider_core.contribution_errors import CallRejected, ErrorCode
from provider_core.tools import duplicate_json_fields
from provider_core.type_requirements import require_instance, require_type


class PayloadRejected(CallRejected):
    """The payload does not match its declared portable representation."""

    class Code(ErrorCode):
        INVALID_JSON = auto()
        DUPLICATE_FIELD = auto()
        INVALID_VALUE = auto()

    def __init__(self, message: str, *, code: PayloadRejected.Code) -> None:
        require_instance(code, self.Code)

        super().__init__(code=code, message=message)

        with sensitivity(Sensitivity.INPUT, independent=True):
            payload_rejection = message

            self._diagnostic = replace(
                DiagnosticSnapshot.from_message(t"{payload_rejection=}"),
                error_type=type(self).__name__
            )

        self._captured_diagnostic = None
        self.args = (render(self._diagnostic, allowed=frozenset({Sensitivity.PUBLIC})),)

    def retained_diagnostic(self) -> DiagnosticSnapshot:
        """Freeze codec evidence once, after Python attaches its native cause."""

        if self._captured_diagnostic is None:
            native = snapshot(self)

            self._captured_diagnostic = replace(
                self._diagnostic,
                cause=native.cause,
                context=native.context,
                children=native.children,
                notes=native.notes,
                locations=native.locations,
                omitted=self._diagnostic.omitted or native.omitted,
            )

        return self._captured_diagnostic


@runtime_checkable
class PayloadCodec[T](Protocol):
    """Convert one declared payload format to and from a provider-owned type."""

    @property
    def format(self) -> str: ...

    @property
    def value_type(self) -> type[T]: ...

    def decode(self, payload: bytes) -> T: ...

    def encode(self, value: T) -> bytes: ...


@dataclass(frozen=True, slots=True, init=False)
class EncodedPayload:
    """Freeze one codec's format and encoded bytes for evidence and delivery.

    Encode at construction, before the caller releases its result or resources.
    Retried publication reads these same bytes without consulting the codec again.
    """

    format: str
    content: bytes = field(repr=False)

    def __init__[T](self, *, codec: PayloadCodec[T], value: T) -> None:
        require_instance(codec, PayloadCodec)
        payload_format = codec.format

        _require_format(payload_format)
        content = codec.encode(value)

        require_type(content, bytes)
        object.__setattr__(self, "format", payload_format)
        object.__setattr__(self, "content", content)


@runtime_checkable
class StateBinding[T](Protocol):
    """Turn host-owned named live values into one provider-owned state struct."""

    @property
    def names(self) -> tuple[str, ...]: ...

    @property
    def value_type(self) -> type[T]: ...

    def bind(self, values: Mapping[str, object]) -> T: ...


def _require_format(payload_format: object) -> None:
    require_type(payload_format, str)

    if not (
        (payload_format) and
        all(
            ((character.isprintable()) and (not character.isspace()))
            for character in payload_format
        )
    ):
        raise ValueError(f"{reprlib.repr(payload_format)=} should be nonempty printable text without whitespace")


def _reject_constant(nonfinite_token: str) -> None:
    raise PayloadRejected(f"JSON has {nonfinite_token=}", code=PayloadRejected.Code.INVALID_JSON)


def _unique_fields(field_pairs: list[tuple[str, object]]) -> dict[str, object]:
    if duplicate_fields := duplicate_json_fields(field_pairs):
        raise PayloadRejected(f"JSON has {duplicate_fields=}", code=PayloadRejected.Code.DUPLICATE_FIELD)

    return dict(field_pairs)


def _read_json(payload: bytes) -> object:
    require_type(payload, bytes)

    try:
        return json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_constant,
        )
    except UnicodeDecodeError as error:
        invalid_utf8_byte_offset = error.start

        raise PayloadRejected(
            f"Payload has {invalid_utf8_byte_offset=}",
            code=PayloadRejected.Code.INVALID_JSON,
        ) from error
    except json.JSONDecodeError as error:
        line_number = error.lineno
        column_number = error.colno

        raise PayloadRejected(
            f"Payload JSON is invalid at {line_number=}, {column_number=}",
            code=PayloadRejected.Code.INVALID_JSON,
        ) from error


@cache
def _resolved_hints(value_type: type[object]) -> dict[str, object]:
    return get_type_hints(value_type, include_extras=True)


def _dataclass_fields(value_type: type[object]):
    require_instance(value_type, type)

    if not is_dataclass(value_type):
        raise TypeError(f"{value_type=}; expected a dataclass type")

    declared_fields = fields(value_type)

    if any((not field.init) for field in declared_fields):
        non_init_field = next(field.name for field in declared_fields if not field.init)

        raise TypeError(f"{value_type.__qualname__ = }.{non_init_field = } must participate in construction")

    annotations = _resolved_hints(value_type)
    declared_names = {field.name for field in declared_fields}

    if set(annotations) != declared_names:
        raise TypeError(f"{value_type.__qualname__ = } must annotate every init field and no non-field names")

    return (declared_fields, annotations)


@dataclass(frozen=True, slots=True, kw_only=True)
class JsonDataclassCodec[T]:
    """Use Pydantic's type semantics within the SDK's JSON transport contract.

    Incoming JSON rejects duplicate keys and nonfinite numbers, and Pydantic
    validates fields in strict mode with unknown record fields forbidden.
    Serialization uses Pydantic's documented conversions and treats serializer
    warnings as errors. Scientific validity remains the contribution's concern.
    """

    format: str
    value_type: type[T]

    @classmethod
    def for_type(cls, value_type: type[T]) -> JsonDataclassCodec[T]:
        """Derive the SDK's default JSON identity from the declared Python type."""

        return cls(
            format=f"python-json.v1:{value_type.__module__}.{value_type.__qualname__}",  # machine-string: Default codec identity combines the representation version and declared Python type.
            value_type=value_type,
        )

    def __post_init__(self) -> None:
        _require_format(self.format)
        require_instance(self.value_type, type)

        if not is_dataclass(self.value_type):
            raise TypeError(f"{self.value_type=} should be a dataclass type")

        _adapter(value_type=self.value_type)

    def json_schema(self) -> dict:
        return dataclass_json_schema(value_type=self.value_type)

    def decode(self, payload: bytes) -> T:
        # Retain lexical JSON checks that are independent of the scientific type
        try:
            payload_fields = _read_json(payload)
            encoded = json.dumps(payload_fields, allow_nan=False)
        except (ValueError, RecursionError) as error:
            raise PayloadRejected(
                "Payload JSON contains a nonfinite number or exceeds the interpreter numeric or nesting limits",
                code=PayloadRejected.Code.INVALID_JSON,
            ) from error

        try:
            return _adapter(value_type=self.value_type).validate_json(
                encoded,
                strict=True,
                extra="forbid",
                by_alias=False,
                by_name=True,
            )
        except ValidationError as error:
            raise PayloadRejected(
                error.json(include_input=False, include_url=False, include_context=False),
                code=PayloadRejected.Code.INVALID_VALUE,
            ) from error

    def encode(self, value: T) -> bytes:
        require_type(value, self.value_type)

        payload_fields = _adapter(value_type=self.value_type).dump_python(
            value,
            mode="json",
            warnings="error",
            context={
                "diagnostic_redactor": redact_credential_fields,
            },
        )

        return json.dumps(payload_fields, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


@dataclass(frozen=True, slots=True, kw_only=True)
class DataclassStateBinding[T]:
    """Bind exact named live values into a provider-owned dataclass."""

    value_type: type[T]

    def __post_init__(self) -> None:
        (declared_fields, hints) = _dataclass_fields(self.value_type)

        for state_field in declared_fields:
            annotation = hints[state_field.name]

            if (get_origin(annotation) is not None) or (annotation in (Any, object)):
                raise TypeError(f"{self.value_type.__qualname__ = }.{state_field.name = } must name a concrete live-state class")

    @property
    def names(self) -> tuple[str, ...]:
        # repo-check: allow-tuple-generator -- StateBinding.names exposes immutable field order for matching declared live-state inputs.
        return tuple(field.name for field in fields(self.value_type))

    def bind(self, values: Mapping[str, object]) -> T:
        require_instance(values, Mapping)

        received_state_names = set(values)
        expected_state_names = set(self.names)

        if not (received_state_names == expected_state_names):
            raise ValueError(f"{reprlib.repr(received_state_names)=} should match {reprlib.repr(expected_state_names)=}")

        annotations = _resolved_hints(self.value_type)

        for (name, state_value) in values.items():
            expected_type = annotations[name]

            require_type(
                state_value,
                expected_type,
                error_factory=lambda diagnostic: TypeError(f"{name=}; " + diagnostic),
            )

        return self.value_type(**values)
