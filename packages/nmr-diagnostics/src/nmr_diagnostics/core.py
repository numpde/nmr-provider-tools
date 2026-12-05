"""Freeze producer facts before their context or mutable inputs disappear."""

from contextlib import contextmanager
from contextvars import ContextVar
from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum, auto
import re
from string.templatelib import Template
from typing import Callable, Iterator, LiteralString
from uuid import uuid4


class Sensitivity(Enum):
    """Classify diagnostic values independently of log severity and access rights.

    These categories have no clearance ordering: OPERATOR does not include
    INPUT. A sink must establish source/provider access separately before
    allowing categories. Even PUBLIC requires explicit allowance in render();
    SECRET is always withheld. Literal message text is authored prose outside
    these value labels and must itself be suitable for every recipient.
    """

    # Reviewed facts suitable for any recipient, without private source or
    # deployment details. Calling a value PUBLIC is an author responsibility.
    PUBLIC = auto()

    # Scientific input and derived facts, such as decoded/expected point counts.
    # Disclosure requires access to the particular source, not just this label.
    INPUT = auto()

    # Provider operational details, such as worker paths or deployment settings.
    # Job access alone does not authorize them; credentials belong to SECRET.
    OPERATOR = auto()

    # Credentials, tokens and other values excluded from diagnostic capture.
    # The snapshot retains an omission marker instead of the wrapped value;
    # adding SECRET to a renderer's allowed set cannot reveal it.
    SECRET = auto()

    # Unreviewed values whose contents may mix scientific and operational data.
    # This is the default for unqualified values and captured foreign exception
    # args/notes. It records uncertain provenance, not a higher clearance level.
    EXTERNAL = auto()


_current = ContextVar("diagnostic_sensitivity", default=Sensitivity.EXTERNAL)
_origin: ContextVar[str | None] = ContextVar("diagnostic_origin", default=None)


@contextmanager
def sensitivity(level: Sensitivity, *, independent: bool = False) -> Iterator[None]:
    """Classify new facts without granting access.

    A source-read or batch-entry owner uses independent=True to start a fresh
    origin even beneath another context or copied async task context. Ordinary
    same-operation helpers inherit their origin. Never wrap mixed sources in
    one origin and infer provenance later from their equal input values.
    """

    if not isinstance(level, Sensitivity):
        raise TypeError("Sensitivity must be a Sensitivity member")

    token = _current.set(level)
    origin_token = _origin.set(uuid4().hex if independent else (_origin.get() or uuid4().hex))

    try:
        yield
    finally:
        _current.reset(token)
        _origin.reset(origin_token)


@dataclass(frozen=True, slots=True, repr=False)
class Sensitive[T]:
    value: T
    level: Sensitivity

    def __post_init__(self) -> None:
        if not isinstance(self.level, Sensitivity):
            raise TypeError("Sensitivity must be a Sensitivity member")

    def __repr__(self) -> str:
        return "<Sensitive: withheld>"


type Scalar = str | int | float | bool | None


@dataclass(frozen=True, slots=True, repr=False)
class _Value:
    levels: frozenset[Sensitivity]
    scalar: Scalar = None
    children: tuple[_Value, ...] | None = None
    unavailable: str | None = None
    origin: str | None = field(default_factory=_origin.get)

    def __repr__(self) -> str:
        return "<diagnostic value: withheld>"


@dataclass(frozen=True, slots=True, repr=False)
class _Field:
    value: _Value
    conversion: str | None
    format_spec: str


@dataclass(frozen=True, slots=True, repr=False)
class _Message:
    parts: tuple[str | _Field, ...]

    def __repr__(self) -> str:
        return "<diagnostic message: withheld>"


@dataclass(frozen=True, slots=True, repr=False)
class _Location:
    file: _Value
    function: _Value
    line: _Value

    def __repr__(self) -> str:
        return "<diagnostic location: withheld>"


@dataclass(frozen=True, slots=True, repr=False)
class DiagnosticSnapshot:
    """Bounded immutable evidence; no native exceptions or frames retained."""

    occurrence: str
    error_type: str | None
    _message: _Message
    cause: DiagnosticSnapshot | None = None
    context: DiagnosticSnapshot | None = None
    children: tuple[DiagnosticSnapshot, ...] = ()
    notes: tuple[_Value, ...] = ()
    omitted: bool = False
    locations: tuple[_Location, ...] = ()
    origin: str | None = None

    def __repr__(self) -> str:
        return "<DiagnosticSnapshot: withheld>"

    @classmethod
    def from_message(cls, message: Template | LiteralString) -> DiagnosticSnapshot:
        """Freeze an observation without inventing an exception or traceback.

        Issue/result and logging owners use this at their retention boundary;
        scientific callers can keep supplying ordinary messages to those owners.
        """

        origin = _origin.get() or uuid4().hex
        token = _origin.set(origin)

        try:
            return cls(uuid4().hex, None, _message(message), origin=origin)
        finally:
            _origin.reset(token)

    def redacted(self, redact_text: Callable[[str], str], *, drop_external_text: bool = False) -> DiagnosticSnapshot:
        """Derive admitted evidence using the transport owner's text policy.

        The SDK supplies its credential policy at the encoding boundary and may
        omit unreviewed external text. It does not grant access or change labels,
        occurrence identity or the original local snapshot. Omitted long values
        cannot be recovered; shorter values are redacted before size checks.
        """
        remaining = [1056]

        def text(original, maximum):
            protected = redact_text(original)

            if not (type(protected) is str):
                raise TypeError("Diagnostic admission must return text")

            return protected if len(protected) <= maximum else None

        def fact(original):
            if original.children is not None:
                # repo-check: allow-tuple-generator -- Admission derives another immutable value tree without retaining a lazy dependency on the original.
                return replace(original, children=tuple(fact(child) for child in original.children))

            if type(original.scalar) is str:
                if drop_external_text and (Sensitivity.EXTERNAL in original.levels):
                    return replace(
                        original,
                        scalar=None,
                        unavailable="unreviewed external text omitted at channel admission"
                    )

                protected = text(original.scalar, 2048)

                if protected is None:
                    return replace(original, scalar=None, unavailable="redacted string capture bound")

                return replace(original, scalar=protected)

            return original

        def node(original, depth):
            remaining[0] -= 1

            if not ((remaining[0] >= 0) and (depth <= 8)):
                raise ValueError("Diagnostic admission graph exceeds bounds")

            parts = []
            omitted = original.omitted
            preceding_literal = ""

            for part in original._message.parts:
                if type(part) is str:
                    preceding_literal = part
                    protected = text(part, 8192)

                    parts.append(protected if protected is not None else "[message omitted by admission bound]")
                    omitted = omitted or (protected is None)
                else:
                    # A credential label can be in the preceding literal while
                    # its value is a separate interpolation. Probe the label
                    # with a harmless token so policy can protect the field
                    # without formatting or flattening its actual value.
                    marker = "DIAGNOSTIC_FIELD_PROBE"

                    labeled_probe = preceding_literal + marker
                    protected_probe = redact_text(labeled_probe)

                    if marker not in protected_probe:
                        admitted = replace(
                            part.value,
                            scalar=None,
                            children=None,
                            unavailable="credential field omitted at channel admission",
                        )
                    else:
                        admitted = fact(part.value)

                    parts.append(replace(part, value=admitted))

            return replace(
                original,
                error_type=None
                if original.error_type is None
                else (text(original.error_type, 512) or "[type omitted by admission bound]"),
                _message=_Message(tuple(parts)),
                cause=None if original.cause is None else node(original.cause, depth + 1),
                context=None if original.context is None else node(original.context, depth + 1),
                # repo-check: allow-tuple-generator -- Eagerly retain admitted group members in the immutable output graph.
                children=tuple(
                    node(child, depth + 1)
                    for child in original.children
                ),
                # repo-check: allow-tuple-generator -- Eagerly retain admitted notes without exposing a mutable collection.
                notes=tuple(
                    fact(note)
                    for note in original.notes
                ),
                # repo-check: allow-tuple-generator -- Eagerly detach the admitted scalar location records from their original graph.
                locations=tuple(
                    _Location(fact(location.file), fact(location.function), fact(location.line))
                    for location in original.locations
                ),
                omitted=omitted,
            )

        return node(self, 0)

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        """Keep SDK dataclass payloads on the canonical evidence codec.

        Pydantic asks for this hook only when building a consumer schema. The
        optional integration is imported then, so scientific producers retain
        a dependency-free import and do not serialize private fields themselves.
        """
        from .codec import DiagnosticCodec

        return DiagnosticCodec.pydantic_schema()


def _freeze(value: object, levels: frozenset[Sensitivity], budget: list[int], depth: int = 0) -> _Value:
    if (budget[0] <= 0) or (depth >= 8):
        return _Value(levels, unavailable="capture bound")

    budget[0] -= 1

    if type(value) is Sensitive:
        # An explicit outer wrapper replaces the ambient default. Nested wrappers
        # add restrictions; a PUBLIC wrapper cannot erase an inner SECRET.
        return _freeze(value.value, levels | {value.level}, budget, depth + 1)

    if Sensitivity.SECRET in levels:
        return _Value(levels, unavailable="secret excluded")

    if type(value) is str:
        if len(value) > 2048:
            # A prefix can split a credential before a later informed boundary
            # can redact it. Retain the whole scalar or omit it explicitly.
            return _Value(levels, unavailable="string capture bound")

        return _Value(levels, value)

    if (type(value) is int) or (type(value) is float) or (type(value) is bool) or (value is None):
        if (type(value) is int) and (value.bit_length() > 4096):
            return _Value(levels, unavailable="integer capture bound")

        return _Value(levels, value)

    if (type(value) is tuple) or (type(value) is list):
        # repo-check: allow-tuple-generator -- Frozen snapshots must not retain a mutable collection or a lazy iterator over caller-owned inputs.
        children = tuple(_freeze(item, levels, budget, depth + 1) for item in value[:32])

        if len(value) > 32:
            children += (_Value(levels, unavailable="items omitted"),)

        return _Value(levels, children=children)

    return _Value(levels, unavailable="unsupported value")


def _supported_format_spec(format_spec):
    """Admit only bounded scalar formatting, never opaque nested spec values."""

    return (re.fullmatch(r"[<>=^+ -]?[0-9]{0,2}(?:\.[0-9]{1,2})?[bcdeEfFgGnosxX%]?", format_spec) is not None)


def _message(message: Template | LiteralString) -> _Message:
    if type(message) is str:
        if len(message) > 8192:
            # The codec's literal bound includes the reduction marker.
            truncation_marker = "[truncated]"

            message = message[: 8192 - len(truncation_marker)] + truncation_marker

        return _Message((message,))

    if not (type(message) is Template):
        raise TypeError("Diagnostic message must be a Template or literal text")

    budget = [128]
    parts: list[str | _Field] = []

    for part in message:
        if len(parts) >= 128:
            parts.append("[message truncated]")
            break

        if isinstance(part, str):
            parts.append(part[:2048] + ("[truncated]" if len(part) > 2048 else ""))
        else:
            levels = frozenset() if type(part.value) is Sensitive else frozenset({_current.get()})

            format_spec = part.format_spec if _supported_format_spec(part.format_spec) else "unsupported"

            parts.append(_Field(_freeze(part.value, levels, budget), part.conversion, format_spec))

    return _Message(tuple(parts))


class DiagnosticError(Exception):
    """Own message values now; Python attaches chained causes after construction."""

    def __init__(self, message: Template | LiteralString) -> None:
        self._diagnostic_origin = _origin.get() or uuid4().hex

        token = _origin.set(self._diagnostic_origin)

        try:
            self._diagnostic_message = _message(message)
        finally:
            _origin.reset(token)

        self._diagnostic_occurrence = uuid4().hex

        # Exception.args and standard repr must never contain the raw Template.
        super().__init__(_render_message(self._diagnostic_message, frozenset()))


def snapshot(
    error: BaseException,
    *,
    related: Callable[[BaseException], Iterator[BaseException | DiagnosticSnapshot]] | None = None,
    details: Callable[[BaseException], Template | LiteralString | None] | None = None,
) -> DiagnosticSnapshot:
    """Capture once at a result/retention boundary, after causes are attached."""
    seen: set[int] = set()
    remaining = [32]

    def locations(current):
        # Keep scalar provenance from the deepest frames; never inspect locals,
        # load source lines, or retain code/frame/traceback objects in a snapshot.
        retained = deque(maxlen=8)

        count = 0
        traceback = current.__traceback__

        while traceback is not None:
            code = traceback.tb_frame.f_code
            levels = frozenset({Sensitivity.OPERATOR})

            retained.append(
                _Location(
                    _freeze(code.co_filename, levels, [16]),
                    _freeze(code.co_name, levels, [16]),
                    _freeze(traceback.tb_lineno, levels, [16]),
                ),
            )

            count += 1
            traceback = traceback.tb_next

        return (tuple(retained), count > 8)

    def visit(current: BaseException | DiagnosticSnapshot, depth: int) -> DiagnosticSnapshot:
        if isinstance(current, DiagnosticSnapshot):
            (occurrence, origin) = (current.occurrence, current.origin)
        else:
            occurrence = current._diagnostic_occurrence if isinstance(current, DiagnosticError) else uuid4().hex
            origin = current._diagnostic_origin if isinstance(current, DiagnosticError) else None

        if (id(current) in seen) or (remaining[0] <= 0) or (depth >= 8):
            return DiagnosticSnapshot(
                occurrence,
                "omitted",
                _Message(("[cause omitted]",)),
                omitted=True,
                origin=origin
            )

        seen.add(id(current))
        remaining[0] -= 1

        if isinstance(current, DiagnosticSnapshot):
            # Retained graphs consume this composition's depth/node budget too.
            # Their facts and origin stay owned by the original capture.
            return replace(
                current,
                cause=None if current.cause is None else visit(current.cause, depth + 1),
                context=None if current.context is None else visit(current.context, depth + 1),
                children=tuple(
                    visit(child, depth + 1)
                    for child in current.children[:32]
                ),
                omitted=current.omitted or (len(current.children) > 32),
            )

        if isinstance(current, DiagnosticError):
            message = current._diagnostic_message
        else:
            # No arbitrary __str__/repr or traceback locals. Unknown args and notes
            # retain external classification even beneath a known INPUT error.
            message = _Message((_Field(_freeze(current.args, frozenset({Sensitivity.EXTERNAL}), [128]), None, ""),))

            if details is not None:
                owned = details(current)

                if owned is not None:
                    # Reviewed native-owner facts belong to this node. Never
                    # inherit a wrapper's source or mint a new authorized cause.
                    token = _origin.set(origin)

                    try:
                        extra = _message(owned)
                    finally:
                        _origin.reset(token)

                    message = _Message((*message.parts, "; ", *extra.parts))

        cause = visit(current.__cause__, depth + 1) if current.__cause__ is not None else None
        context = None

        if (cause is None) and (not current.__suppress_context__) and (current.__context__ is not None):
            context = visit(current.__context__, depth + 1)

        # repo-check: allow-tuple-generator -- Eagerly detach group members from native exception objects into the immutable snapshot.
        children = (
            tuple(
                visit(child, depth + 1)
                for child in current.exceptions[:32]
            )
            if isinstance(current, BaseExceptionGroup)
            else ()
        )

        relations_omitted = False

        if related is not None:
            owned = []

            for child in related(current):
                if (
                    (child is not None) and
                    (child is not current.__cause__) and
                    (not ((context is not None) and (child is current.__context__)))
                ):
                    if (len(children) + len(owned)) >= 32:
                        relations_omitted = True

                        break

                    owned.append(visit(child, depth + 1))

            children += tuple(owned)

        notes = getattr(current, "__notes__", ())
        notes_omitted = (type(notes) in (list, tuple)) and (len(notes) > 8)

        # repo-check: allow-tuple-generator -- Snapshot notes eagerly so later mutation cannot alter retained evidence.
        frozen_notes = (
            tuple(
                _freeze(note, frozenset({Sensitivity.EXTERNAL}), [16])
                for note in notes[:8]
            )
            if type(notes) in (list, tuple)
            else ()
        )

        (captured_locations, locations_omitted) = locations(current)

        return DiagnosticSnapshot(
            occurrence,
            type(current).__name__,
            message,
            cause,
            context,
            children,
            frozen_notes,
            (locations_omitted) or
            (relations_omitted) or
            (notes_omitted) or
            (isinstance(current, BaseExceptionGroup) and (len(current.exceptions) > 32)),
            captured_locations,
            origin,
        )

    return visit(error, 0)


def _value_text(
    value: _Value,
    allowed: frozenset[Sensitivity],
    conversion: str | None = None,
    format_spec: str = "",
    *,
    origins: frozenset[str] | None = None,
) -> str:
    if (Sensitivity.SECRET in value.levels) or not value.levels.issubset(allowed):
        return "[withheld]"

    if (origins is not None) and (Sensitivity.INPUT in value.levels) and (value.origin not in origins):
        return "[withheld: source]"

    if (
        (origins is not None) and
        (Sensitivity.OPERATOR in value.levels) and
        (value.origin is not None) and
        (value.origin not in origins)
    ):
        return "[withheld: origin]"

    if value.unavailable is not None:
        return "[unavailable: " + value.unavailable + "]"

    if value.children is not None:
        return "[" + ", ".join(_value_text(child, allowed, "r", origins=origins) for child in value.children) + "]"

    scalar = value.scalar

    if conversion == "r":
        scalar = repr(scalar)
    elif conversion == "a":
        scalar = ascii(scalar)
    elif conversion == "s":
        scalar = str(scalar)

    # Limit width/precision before built-in formatting can allocate large output.
    # Only the small common scalar spec language is admitted; no object hooks.
    if not _supported_format_spec(format_spec):
        return "[unavailable: format spec]"

    try:
        rendered = format(scalar, format_spec)
    except (ValueError, TypeError):
        return "[unavailable: scalar format]"

    return "".join((character if character.isprintable() else ascii(character)[1:-1]) for character in rendered)


def _render_message(
    message: _Message,
    allowed: frozenset[Sensitivity],
    *,
    origins: frozenset[str] | None = None
) -> str:
    return "".join(
        (
            part
            if isinstance(part, str)
            else _value_text(part.value, allowed, part.conversion, part.format_spec, origins=origins)
        )
        for part in message.parts
    )


def render(
    error: BaseException | DiagnosticSnapshot,
    *,
    allowed: frozenset[Sensitivity] = frozenset(),
    origins: frozenset[str] | None = None,
) -> str:
    """Classification-only view, not authorization for a Job or mixed-source graph.

    SECRET is never rendered. Callers retaining evidence pass a snapshot; native
    errors are captured for this synchronous view only. Sinks own source access.
    """
    captured = error if isinstance(error, DiagnosticSnapshot) else snapshot(error)
    lines: list[str] = []

    def append(node: DiagnosticSnapshot, relation: str) -> None:
        heading = "" if node.error_type is None else node.error_type + ": "

        lines.append(relation + heading + _render_message(node._message, allowed, origins=origins))

        visible_locations = node.locations if Sensitivity.OPERATOR in allowed else ()

        if node.locations and (not visible_locations):
            lines.append("[operator locations withheld]")

        for location in visible_locations:
            coordinates = (
                "file=" + _value_text(location.file, allowed, "r"),
                "function=" + _value_text(location.function, allowed, "r"),
                "line=" + _value_text(location.line, allowed),
            )

            lines.append("Location: " + "; ".join(coordinates))

        for note in node.notes:
            lines.append("Note: " + _value_text(note, allowed, origins=origins))

        if node.cause is not None:
            append(node.cause, "Caused by ")

        if node.context is not None:
            append(node.context, "During handling of ")

        for child in node.children:
            append(child, "Group member ")

        if node.omitted:
            lines.append("[evidence omitted]")

    append(captured, "")
    result = "\n".join(lines)

    return result[:32768] + ("\n"
        "[output truncated]" if len(result) > 32768 else "")
