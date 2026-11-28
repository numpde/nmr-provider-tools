"""One bounded, versioned encoding of captured diagnostic evidence.

This is a private evidence codec, not a public projection. The channel owner
must admit the sender and source scope before transmitting these bytes. Only
the closed snapshot schema is reconstructed; Python class names are never
imported and object hooks, pickle and generic dataclass serialization are absent.
"""

from dataclasses import dataclass
import json
import math

from .core import DiagnosticSnapshot, Sensitivity, _Field, _Location, _Message, _Value, _supported_format_spec


MAX_DIAGNOSTIC_BYTES = 2 * 1024 * 1024


def _unique_fields(pairs):
    document = {}

    for (name, encoded) in pairs:
        if name in document:
            raise ValueError("Diagnostic JSON contains a duplicate field")

        document[name] = encoded

    return document


def _reject_constant(token):
    raise ValueError("Diagnostic JSON numbers must be finite; nonfinite facts use explicit tags")


def _record(document, fields):
    if not ((type(document) is dict) and (set(document) == fields)):
        raise ValueError("Diagnostic record has an unexpected shape")

    return document


def _sequence(sequence, maximum):
    if not ((type(sequence) is list) and (len(sequence) <= maximum)):
        raise ValueError("Diagnostic sequence has an unexpected type or length")

    return sequence


def _text(text, maximum):
    if not ((type(text) is str) and (len(text) <= maximum)):
        raise ValueError("Diagnostic text has an unexpected type or length")

    return text


def _encode_scalar(scalar):
    if (type(scalar) is float) and not math.isfinite(scalar):
        return {"nonfinite": "nan" if math.isnan(scalar) else "+inf" if scalar > 0 else "-inf"}

    return scalar


def _encode_value(captured, budget, depth=0):
    budget[0] -= 1

    if not ((type(captured) is _Value) and (budget[0] >= 0) and (depth <= 8)):
        raise ValueError("Diagnostic value has an unsupported shape or exceeds bounds")

    if not ((type(captured.levels) is frozenset) and all((type(level) is Sensitivity) for level in captured.levels)):
        raise ValueError("Diagnostic sensitivity labels are unsupported")

    if (captured.children is not None) and (not ((type(captured.children) is tuple) and (len(captured.children) <= 33))):
        raise ValueError("Diagnostic children must be a bounded immutable sequence")

    _decode_scalar(_encode_scalar(captured.scalar))

    return {
        "levels": sorted(level.name for level in captured.levels),
        "scalar": _encode_scalar(captured.scalar),
        "children": None if captured.children is None else [_encode_value(child, budget, depth + 1) for child in captured.children],
        "unavailable": captured.unavailable,
        "origin": captured.origin,
    }


def _encode_snapshot(captured, node_budget, value_budget, depth=0):
    node_budget[0] -= 1

    if not ((type(captured) is DiagnosticSnapshot) and (node_budget[0] >= 0) and (depth <= 8)):
        raise ValueError("Diagnostic graph has an unsupported shape or exceeds bounds")

    if not ((type(captured._message) is _Message) and (type(captured._message.parts) is tuple) and (len(captured._message.parts) <= 129)):
        raise ValueError("Diagnostic message must be a bounded immutable record")

    if not ((type(captured.children) is tuple) and (len(captured.children) <= 32) and (type(captured.notes) is tuple) and (len(captured.notes) <= 8)):
        raise ValueError("Diagnostic children and notes must be bounded immutable sequences")

    for part in captured._message.parts:
        if (type(part) is not str) and (type(part) is not _Field):
            raise ValueError("Diagnostic message contains an unsupported part")

    if not ((type(captured.locations) is tuple) and (len(captured.locations) <= 8) and all((type(location) is _Location) for location in captured.locations)):
        raise ValueError("Diagnostic locations must be bounded immutable records")

    return {
        "occurrence": captured.occurrence,
        "error_type": captured.error_type,
        "message": [
            (part if isinstance(part, str) else {
                "value": _encode_value(part.value, value_budget),
                "conversion": part.conversion,
                "format_spec": part.format_spec,
            })
            for part in captured._message.parts
        ],
        "cause": None if captured.cause is None else _encode_snapshot(captured.cause, node_budget, value_budget, depth + 1),
        "context": None if captured.context is None else _encode_snapshot(captured.context, node_budget, value_budget, depth + 1),
        "children": [_encode_snapshot(child, node_budget, value_budget, depth + 1) for child in captured.children],
        "notes": [_encode_value(note, value_budget) for note in captured.notes],
        "omitted": captured.omitted,
        "origin": captured.origin,
        "locations": [
            {"file": _encode_value(location.file, value_budget), "function": _encode_value(location.function, value_budget), "line": _encode_value(location.line, value_budget)}
            for location in captured.locations
        ],
    }


def _decode_scalar(scalar):
    if (scalar is None) or (type(scalar) is bool):
        return scalar

    if (type(scalar) is float) and math.isfinite(scalar):
        return scalar

    if (type(scalar) is int) and (scalar.bit_length() <= 4096):
        return scalar

    if type(scalar) is str:
        return _text(scalar, 4096)

    if type(scalar) is dict:
        _record(scalar, {"nonfinite"})
        token = scalar["nonfinite"]

        if token == "nan":
            return float("nan")

        if token == "+inf":
            return float("inf")

        if token == "-inf":
            return float("-inf")

    raise ValueError("Diagnostic scalar has an unsupported type or tag")


def _decode_value(document, budget, depth=0):
    budget[0] -= 1

    if not ((budget[0] >= 0) and (depth <= 8)):
        raise ValueError("Diagnostic values exceed capture bounds")

    _record(document, {"levels", "scalar", "children", "unavailable", "origin"})
    labels = _sequence(document["levels"], len(Sensitivity))

    if (not labels) or not all(((type(label) is str) and (label in Sensitivity.__members__)) for label in labels):
        raise ValueError("Diagnostic sensitivity label is unknown")

    if not (len(labels) == len(set(labels))):
        raise ValueError("Diagnostic sensitivity labels contain duplicates")

    levels = frozenset(Sensitivity[label] for label in labels)
    scalar = _decode_scalar(document["scalar"])
    unavailable = document["unavailable"]

    if unavailable is not None:
        _text(unavailable, 128)

    children = document["children"]

    if children is not None:
        # repo-check: allow-tuple-generator -- Decode each child eagerly into immutable evidence; retaining the incoming JSON list or a lazy iterator would permit later mutation.
        children = tuple(_decode_value(child, budget, depth + 1) for child in _sequence(children, 33))

    if (children is not None) and (scalar is not None):
        raise ValueError("Diagnostic value cannot contain both a scalar and children")

    if (unavailable is not None) and ((scalar is not None) or (children is not None)):
        raise ValueError("Unavailable diagnostic value cannot also contain evidence")

    if (Sensitivity.SECRET in levels) and ((scalar is not None) or (children is not None)):
        raise ValueError("Secret values cannot be admitted to diagnostic storage")

    origin = _decode_origin(document["origin"])

    return _Value(levels, scalar, children, unavailable, origin)


def _decode_origin(origin):
    if origin is not None:
        _text(origin, 32)
        if not (len(origin) == 32 and all(character in "0123456789abcdef" for character in origin)):
            raise ValueError("Diagnostic origin must be an opaque canonical identity")
    return origin


def _decode_snapshot(document, node_budget, value_budget, depth=0):
    node_budget[0] -= 1

    if not ((node_budget[0] >= 0) and (depth <= 8)):
        raise ValueError("Diagnostic cause graph exceeds capture bounds")

    _record(document, {"occurrence", "error_type", "message", "cause", "context", "children", "notes", "omitted", "locations", "origin"})
    occurrence = _text(document["occurrence"], 32)

    if not ((len(occurrence) == 32) and all((character in "0123456789abcdef") for character in occurrence)):
        raise ValueError("Diagnostic occurrence must be a canonical hexadecimal identity")

    error_type = None if document["error_type"] is None else _text(document["error_type"], 512)
    parts = []

    for encoded in _sequence(document["message"], 129):
        if type(encoded) is str:
            parts.append(_text(encoded, 8192))
        else:
            _record(encoded, {"value", "conversion", "format_spec"})
            conversion = encoded["conversion"]

            if conversion not in (None, "s", "r", "a"):
                raise ValueError("Diagnostic conversion is unsupported")

            format_spec = _text(encoded["format_spec"], 128)

            if (format_spec != "unsupported") and not _supported_format_spec(format_spec):
                raise ValueError("Diagnostic format spec must use the admitted scalar grammar")

            parts.append(_Field(_decode_value(encoded["value"], value_budget), conversion, format_spec))

    cause = None if document["cause"] is None else _decode_snapshot(document["cause"], node_budget, value_budget, depth + 1)
    context = None if document["context"] is None else _decode_snapshot(document["context"], node_budget, value_budget, depth + 1)

    if (cause is not None) and (context is not None):
        raise ValueError("Diagnostic graph cannot expose both an explicit cause and suppressed context")

    # repo-check: allow-tuple-generator -- Retain eagerly admitted group members without sharing the mutable JSON list.
    children = tuple(_decode_snapshot(child, node_budget, value_budget, depth + 1) for child in _sequence(document["children"], 32))

    # repo-check: allow-tuple-generator -- Retain eagerly admitted notes as part of the immutable graph.
    notes = tuple(_decode_value(note, value_budget) for note in _sequence(document["notes"], 8))

    omitted = document["omitted"]
    locations = []

    for location in _sequence(document["locations"], 8):
        _record(location, {"file", "function", "line"})
        coordinates = [_decode_value(location[name], value_budget) for name in ("file", "function", "line")]

        if not all((Sensitivity.OPERATOR in coordinate.levels) for coordinate in coordinates):
            raise ValueError("Diagnostic call-site coordinates must retain operator classification")

        for coordinate in coordinates[:2]:
            if (coordinate.unavailable is None) and (not ((type(coordinate.scalar) is str) and (coordinate.children is None))):
                raise ValueError("Diagnostic file and function coordinates must be text or explicitly unavailable")

        line = coordinates[2]

        if not ((type(line.scalar) is int) and (0 < line.scalar <= ((2 ** 31) - 1)) and (line.children is None) and (line.unavailable is None)):
            raise ValueError("Diagnostic line coordinate must be a positive bounded integer")

        locations.append(_Location(*coordinates))

    if not (type(omitted) is bool):
        raise ValueError("Diagnostic omission marker must be boolean")

    return DiagnosticSnapshot(occurrence, error_type, _Message(tuple(parts)), cause, context, children, notes, omitted, tuple(locations), _decode_origin(document["origin"]))


@dataclass(frozen=True, slots=True)
class DiagnosticCodec:
    """Encode snapshots for an admitted private channel, without projection.

    ``format`` and ``value_type`` also satisfy provider-core's payload codec
    protocol. Decoding validates the complete closed schema and preserves
    occurrence identity, field classifications and nonfinite scientific facts.
    The receiver must bind source authority independently of these bytes.
    """

    format = "nmr.diagnostic.v1"
    value_type = DiagnosticSnapshot

    @classmethod
    def pydantic_schema(cls):
        """Use the same closed codec for nested SDK dataclass fields.

        Importing the core package never imports Pydantic. A provider runtime
        requesting a schema already owns this optional dependency. Native input
        must be an existing snapshot; JSON input goes through full admission.
        """
        from pydantic_core import core_schema

        codec = cls()

        def from_document(document):
            return codec.decode(json.dumps(document, allow_nan=False).encode("utf-8"))

        def to_document(captured, information):
            # Only the actual SDK encoding owner supplies this operation policy.
            # A standalone codec remains a private primitive, not an admission.
            context = information.context

            projector = context.get("diagnostic_projector") if type(context) is dict else None
            if projector is not None:
                return projector(captured)

            redactor = context.get("diagnostic_redactor") if type(context) is dict else None

            if redactor is not None:
                captured = captured.redacted(redactor, drop_external_text=context.get("diagnostic_drop_external_text", False))

            return json.loads(codec.encode(captured))

        return core_schema.json_or_python_schema(
            json_schema=core_schema.no_info_after_validator_function(from_document, core_schema.dict_schema()),
            python_schema=core_schema.is_instance_schema(DiagnosticSnapshot),
            serialization=core_schema.plain_serializer_function_ser_schema(to_document, when_used="always", info_arg=True),
        )

    def encode(self, captured: DiagnosticSnapshot) -> bytes:
        if not (type(captured) is DiagnosticSnapshot):
            raise TypeError("Diagnostic codec accepts only a captured snapshot")

        try:
            document = {"format": self.format, "diagnostic": _encode_snapshot(captured, [1056], [8192])}
            encoded = json.dumps(document, allow_nan=False, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        except (RecursionError, OverflowError) as cause:
            raise ValueError("Diagnostic snapshot exceeds encoding bounds") from cause

        # Validate authored snapshots as well as incoming JSON. Callers cannot
        # create a malformed snapshot and use encoding as an admission bypass.
        self.decode(encoded)

        return encoded

    def decode(self, payload: bytes) -> DiagnosticSnapshot:
        if not (type(payload) is bytes):
            raise TypeError("Diagnostic codec expects encoded bytes")

        if not (len(payload) <= MAX_DIAGNOSTIC_BYTES):
            raise ValueError("Diagnostic payload exceeds its byte bound")

        try:
            document = json.loads(payload, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)

            _record(document, {"format", "diagnostic"})

            if not (document["format"] == self.format):
                raise ValueError("Diagnostic format revision is unsupported")

            # The snapshotter may add bounded omission leaves after exhausting
            # its retained-node budget. They count against this admission cap.
            return _decode_snapshot(document["diagnostic"], [1056], [8192])
        except (RecursionError, OverflowError, UnicodeDecodeError) as cause:
            raise ValueError("Diagnostic payload cannot be decoded within bounds") from cause
