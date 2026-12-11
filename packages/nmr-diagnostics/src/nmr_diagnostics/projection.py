"""Derive a bounded structured view without exporting the protected codec.

This view admits only public and explicitly authorized source facts. Access is
the caller's responsibility; origin tokens are correlation, never credentials.
Scalar display uses the same implementation as render(), while typed values
remain available to clients. Both representations derive from one frozen fact.
"""

import json
import math

from .core import DiagnosticSnapshot, Scalar, Sensitivity, _Field, _Value, _supported_format_spec, _value_text


type _ProjectedValue = Scalar | dict[str, str] | list[_ProjectedValue]


def _scalar(value: Scalar) -> Scalar | dict[str, str]:
    if (type(value) is float) and not math.isfinite(value):
        return {"nonfinite": "nan" if math.isnan(value) else "+inf" if value > 0 else "-inf"}

    return value


def _fact(
    value: _Value,
    allowed: frozenset[Sensitivity],
    origins: frozenset[str],
    depth: int = 0,
) -> tuple[_ProjectedValue, frozenset[Sensitivity], set[str]] | None:
    """Admit every descendant before emitting a single field-level label."""

    if (value.unavailable is not None) or (not value.levels) or not value.levels.issubset(allowed):
        return None

    if (Sensitivity.INPUT in value.levels) and (value.origin not in origins):
        return None

    if value.children is not None:
        if (depth >= 2) or (len(value.children) > 16):
            return None

        projected_children = [_fact(child, allowed, origins, depth + 1) for child in value.children]

        if any((child is None) for child in projected_children):
            return None

        levels = value.levels.union(*(child[1] for child in projected_children))
        source_origins = set().union(*(child[2] for child in projected_children))

        if Sensitivity.INPUT in value.levels:
            source_origins.add(value.origin)

        return ([child[0] for child in projected_children], levels, source_origins)

    if type(value.scalar) is str:
        if (
            (len(value.scalar) > 512) or
            any(
                ((character == "\x00") or (0xD800 <= ord(character) <= 0xDFFF))
                for character in value.scalar
            )
        ):
            return None

    return (_scalar(value.scalar), value.levels, {value.origin} if Sensitivity.INPUT in value.levels else set())


def _part(
    part: str | _Field,
    allowed: frozenset[Sensitivity],
    origins: frozenset[str],
) -> tuple[str | dict[str, object], bool]:
    if type(part) is str:
        text = "".join(
            (ascii(character)[1:-1] if (character == "\x00") or (0xD800 <= ord(character) <= 0xDFFF) else character)
            for character in part
        )

        return (text[:512], len(text) > 512)

    projected_fact = _fact(part.value, allowed, origins)

    if (projected_fact is None) or not _supported_format_spec(part.format_spec):
        return ({"withheld": True}, True)

    (value, levels, source_origins) = projected_fact

    if len(source_origins) > 1:
        return ({"withheld": True}, True)

    text = _value_text(part.value, allowed, part.conversion, part.format_spec, origins=origins)

    if len(text) > 512:
        return ({"withheld": True}, True)

    return (
        {
            "value": value,
            "text": text,
            "category": "input" if Sensitivity.INPUT in levels else "public",
            "origin": next(iter(source_origins)) if source_origins else part.value.origin,
        },
        False,
    )


def project(
    captured: DiagnosticSnapshot,
    *,
    allowed: frozenset[Sensitivity],
    origins: frozenset[str],
    maximum_bytes: int = 4096
) -> dict[str, object]:
    """Project public/source facts as a flat graph with truthful omissions.

    The result is a detached JSON-compatible view, not diagnostic evidence for
    reclassification. Bounds include compact ASCII JSON encoding. Skeletons
    preserve causes before filling message details; reductions never create a
    new occurrence or claim that the scientific work was complete.
    """

    if type(captured) is not DiagnosticSnapshot:
        raise TypeError(
            f"Cannot project diagnostic facts: {type(captured)=} must be DiagnosticSnapshot; "
            f"capture the diagnostic before selecting facts for export."
        )

    if not allowed.issubset({Sensitivity.PUBLIC, Sensitivity.INPUT}):
        raise ValueError(
            "Cannot project diagnostic facts: allow only PUBLIC and INPUT categories; "
            "operator and secret facts cannot be exported in the structured view."
        )

    if type(maximum_bytes) is not int:
        raise ValueError(
            f"Cannot bound structured diagnostic output: {type(maximum_bytes)=} must be int; "
            f"the byte allowance must be between 512 and 4096 inclusive."
        )

    if not (512 <= maximum_bytes <= 4096):
        raise ValueError(f"Cannot bound structured diagnostic output: {maximum_bytes=} must be between 512 and 4096 inclusive.")

    nodes = []
    originals = [captured]
    document = {"root": 0, "nodes": nodes}

    def encoded_size() -> int:
        return len(json.dumps(document, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii"))

    for original in originals:
        error_type = original.error_type

        if (
            (error_type is not None) and
            (
                (len(error_type) > 128) or
                any(
                    ((character == "\x00") or (0xD800 <= ord(character) <= 0xDFFF))
                    for character in error_type
                )
            )
        ):
            error_type = None

        node = {
            "occurrence": original.occurrence,
            "error_type": error_type,
            "origin": original.origin,
            "message": [],
            "cause": None,
            "context": None,
            "children": [],
            "omitted": original.omitted or bool(original.notes) or bool(original.locations),
        }

        nodes.append(node)

        if (original.error_type is not None) and (node["error_type"] is None):
            node["omitted"] = True

        edges = [("cause", original.cause), ("context", original.context)]

        edges.extend(("children", child) for child in original.children[:16])
        node["omitted"] |= len(original.children) > 16

        for (relation, child) in edges:
            if child is None:
                continue

            if len(originals) >= 16:
                node["omitted"] = True

                continue

            index = len(originals)

            originals.append(child)

            if relation == "children":
                node[relation].append(index)
            else:
                node[relation] = index

    while (encoded_size() > maximum_bytes) and (len(nodes) > 1):
        removed = len(nodes) - 1

        nodes.pop()
        originals.pop()

        for node in nodes:
            for relation in ("cause", "context"):
                if node[relation] == removed:
                    node[relation] = None
                    node["omitted"] = True

            if removed in node["children"]:
                node["children"].remove(removed)
                node["omitted"] = True

    for (node, original) in zip(nodes, originals):
        node["omitted"] |= len(original._message.parts) > 32

        for part in original._message.parts[:32]:
            (rendered, omitted) = _part(part, allowed, origins)

            node["message"].append(rendered)
            node["omitted"] |= omitted

            if encoded_size() > maximum_bytes:
                node["message"].pop()
                node["omitted"] = True

                break

    if encoded_size() > maximum_bytes:
        raise ValueError("Diagnostic identity exceeds the structured projection budget")

    return document
