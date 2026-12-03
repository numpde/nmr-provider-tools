"""Admit the bounded Job-safe diagnostic view, never the private evidence codec.

The API wire contract owns this vocabulary. Provider authority to submit an
Attempt is established elsewhere; origin tokens here enforce internal source
consistency, not independent access rights.
"""

from provider_core.container_guard import require_container

require_container()

import json
import math
import re

from provider_core.response_json import ResponseRejected


MAX_FAILURE_DIAGNOSTIC_BYTES = 4096


def canonical_diagnostic(document):
    return json.dumps(document, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def _reject():
    raise ResponseRejected("Cannot admit structured failure diagnostic: wire shape, source scope or size is invalid")


def _text(value, maximum):
    if type(value) is not str or len(value) > maximum or any(character == "\x00" or 0xD800 <= ord(character) <= 0xDFFF for character in value):
        _reject()


def _identity(value, *, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        _reject()


def _value(value, depth=0):
    if value is None or type(value) is bool:
        return
    if type(value) is str:
        _text(value, 512)
    elif type(value) is int:
        if value.bit_length() > 4096:
            _reject()
    elif type(value) is float:
        if not math.isfinite(value):
            _reject()
    elif type(value) is list:
        if depth >= 2 or len(value) > 16:
            _reject()
        for child in value:
            _value(child, depth + 1)
    elif type(value) is dict:
        if set(value) != {"nonfinite"} or value["nonfinite"] not in ("nan", "+inf", "-inf"):
            _reject()
    else:
        _reject()


def require_failure_diagnostic(document):
    """Check a decoded view before retained delivery or acknowledgement use."""
    if type(document) is not dict or set(document) != {"schema_id", "root", "nodes"}:
        _reject()
    if document["schema_id"] != "nmr.failure_diagnostic.v1" or type(document["root"]) is not int or document["root"] != 0:
        _reject()
    nodes = document["nodes"]
    if type(nodes) is not list or not 1 <= len(nodes) <= 16:
        _reject()
    incoming = [0] * len(nodes)
    ancestor_origins = [frozenset() for _ in nodes]
    for index, node in enumerate(nodes):
        if type(node) is not dict or set(node) != {"occurrence", "error_type", "origin", "message", "cause", "context", "children", "omitted"}:
            _reject()
        _identity(node["occurrence"])
        _identity(node["origin"], nullable=True)
        origins = ancestor_origins[index]
        if node["origin"] is not None:
            origins = origins | {node["origin"]}
        if node["error_type"] is not None:
            _text(node["error_type"], 128)
        if type(node["omitted"]) is not bool or type(node["message"]) is not list or len(node["message"]) > 32:
            _reject()
        for part in node["message"]:
            if type(part) is str:
                _text(part, 512)
            elif type(part) is dict and set(part) == {"withheld"} and part["withheld"] is True:
                continue
            elif type(part) is dict and set(part) == {"value", "text", "category", "origin"}:
                _identity(part["origin"], nullable=True)
                if part["category"] not in ("public", "input"):
                    _reject()
                if part["category"] == "input" and part["origin"] not in origins:
                    _reject()
                _value(part["value"])
                _text(part["text"], 512)
            else:
                _reject()
        if type(node["children"]) is not list or len(node["children"]) > 16:
            _reject()
        edges = [edge for edge in (node["cause"], node["context"]) if edge is not None] + node["children"]
        for edge in edges:
            if type(edge) is not int or not index < edge < len(nodes):
                _reject()
            incoming[edge] += 1
            ancestor_origins[edge] = origins
    if incoming != [0] + [1] * (len(nodes) - 1):
        _reject()
    if len(canonical_diagnostic(document)) > MAX_FAILURE_DIAGNOSTIC_BYTES:
        _reject()
