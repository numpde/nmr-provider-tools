"""Bounded Python 3.14 language experiments, not a diagnostic implementation.

Run offline in the recorded cached Python image. The canaries are synthetic.
Assertions describe observed behavior, including undesirable default behavior.
"""
import asyncio
from contextlib import ContextDecorator
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from enum import Enum, auto
import io
import json
import logging
from logging.handlers import QueueHandler
import queue
from string.templatelib import Template
import sys
import traceback
import statistics
import time
from typing import Annotated, get_type_hints
import weakref


class Level(Enum):
    PUBLIC = auto()
    INPUT = auto()
    OPERATOR = auto()
    SECRET = auto()


@dataclass(frozen=True, repr=False)
class Sensitive[T]:
    value: T = field(repr=False)
    level: Level = Level.OPERATOR

    def __repr__(self):
        return f"<withheld:{self.level.name}>"

    __str__ = __repr__


CURRENT = ContextVar("probe_sensitivity", default=Level.PUBLIC)
results = []


def record(name, evidence):
    results.append({"case": name, "observed": evidence})


def reveal(value, allowed):
    """Only a tiny explicit-rendering witness; no production codecs or policy."""
    if type(value) is Sensitive:
        if value.level not in allowed:
            return "[withheld]"
        return reveal(value.value, allowed)
    if type(value) is Template:
        parts = []
        for part in value:
            if type(part) is str:
                parts.append(part)
            else:
                # Qualification precedes any conversion. This witness deliberately
                # does not implement Python's arbitrary format protocol.
                parts.append(reveal(part.value, allowed))
        return "".join(parts)
    if type(value) in (str, int, float, bool, type(None)):
        return str(value)
    raise TypeError("No reviewed formatter for this value type")


canary = "SYNTHETIC_PRIVATE_CANARY"
template = t"Decoder said {canary}"
assert template.values == (canary,)
assert canary in repr(template)
assert canary in str(ValueError(template))
record("template_default_rendering", "Template retains values, but repr(Template) and str(ValueError(Template)) expose a raw string canary")

qualified = Sensitive(canary, Level.OPERATOR)
message = t"Cannot select {qualified}; matching entries: {2}"
assert canary not in repr(message)
assert reveal(message, {Level.PUBLIC}) == "Cannot select [withheld]; matching entries: 2"
assert canary in reveal(message, {Level.PUBLIC, Level.OPERATOR})
record("wrapper_inside_template", "Explicit renderer preserves count while withholding a wrapped string; authorized operator sees it")

nested = Sensitive(Sensitive(canary, Level.SECRET), Level.PUBLIC)
assert reveal(nested, {Level.PUBLIC}) == "[withheld]"
record("nested_wrapper", "A public outer wrapper does not remove the inner SECRET restriction in recursive projection")

assert asdict(qualified)["value"] == canary
record("generic_dataclass_serialization", "Masked repr is bypassed by dataclasses.asdict; generic serialization is not a disclosure boundary")

numbers = [1]
mutable_template = t"Values: {numbers}"
numbers.append(2)
assert mutable_template.values[0] == [1, 2]
record("mutable_template_values", "Template holds the original mutable value; admission must snapshot it before queueing")

class Loud:
    calls = 0
    def __repr__(self):
        self.calls += 1
        return canary

loud = Loud()
conversion = t"Value: {loud!r}"
assert loud.calls == 0
assert conversion.interpolations[0].conversion == "r"
masked = t"Value: {Sensitive(loud, Level.OPERATOR)!r}"
assert reveal(masked, {Level.PUBLIC}) == "Value: [withheld]"
assert loud.calls == 0
record("conversion_order", "t-string !r is deferred; the witness withholds before conversion and does not call arbitrary repr")

width = "SYNTHETIC_FORMAT_CANARY"
spec = t"{3:{width}}"
assert spec.interpolations[0].format_spec == width
assert width not in spec.values
record("dynamic_format_spec", "Nested format-spec expressions become a plain format_spec string; restricting only interpolation.value misses this channel")

inline = t"{canary:operator}"
assert inline.interpolations[0].format_spec == "operator"
record("format_spec_label", "Custom :operator is syntactically accepted and retained; its semantics require a custom processor")

try:
    raise ValueError("outer") from Sensitive(ValueError(canary), Level.OPERATOR)
except TypeError as failure:
    assert "exception" in str(failure)
else:
    raise AssertionError("A general value wrapper unexpectedly worked as an exception cause")
record("wrapper_as_cause", "raise ... from Sensitive(exception) fails: the cause must be BaseException or None")

cause = FileNotFoundError(2, "missing", canary)
cause._diagnostic_level = Level.OPERATOR
assert type(cause) is FileNotFoundError
assert canary in "".join(traceback.format_exception(cause))
try:
    weakref.ref(cause)
except TypeError:
    pass
else:
    raise AssertionError("Built-in exception became weak-referenceable")
record("exception_metadata", "An attribute preserves exception type, but standard traceback output ignores it; this built-in exception cannot be weak-referenced")

leaf = ValueError("leaf")
leaf._diagnostic_level = Level.OPERATOR
group = ExceptionGroup("group", [leaf, TypeError("other")])
group._diagnostic_level = Level.SECRET
subgroup = group.subgroup(ValueError)
assert not hasattr(subgroup, "_diagnostic_level")
assert subgroup.exceptions[0] is leaf
assert leaf._diagnostic_level is Level.OPERATOR
record("exception_group_derivation", "subgroup drops a group custom attribute while retaining the leaf object and its attribute")

records = queue.Queue()
handler = QueueHandler(records)
log_record = logging.LogRecord("probe", logging.ERROR, __file__, 1, template, (), None)
prepared = handler.prepare(log_record)
assert type(prepared.msg) is str
assert canary in prepared.msg
assert prepared.args is None and prepared.exc_info is None
record("queue_handler", "Default QueueHandler.prepare flattens Template through its repr and clears args/exc_info; capture must precede this")

class Sensitivity(ContextDecorator):
    def __init__(self, level): self.level = level
    def __enter__(self):
        self.token = CURRENT.set(self.level)
        return self
    def __exit__(self, kind, error, tb):
        if error is not None:
            error._diagnostic_level = self.level
        CURRENT.reset(self.token)
        return False

escaped = ValueError("escaping")
try:
    with Sensitivity(Level.OPERATOR):
        raise escaped
except ValueError as same:
    assert same is escaped
assert escaped._diagnostic_level is Level.OPERATOR
assert CURRENT.get() is Level.PUBLIC
with Sensitivity(Level.OPERATOR):
    try:
        raise ValueError("caught inside")
    except ValueError as caught:
        internal = caught
assert not hasattr(internal, "_diagnostic_level")
record("scope_exception_exit", "An exit hook can label an escaping exception without replacing it, but misses exceptions caught inside the block")

with Sensitivity(Level.OPERATOR):
    captured_level = CURRENT.get()
    late_template = t"Later {canary}"
assert captured_level is Level.OPERATOR and CURRENT.get() is Level.PUBLIC
assert not hasattr(late_template, "_diagnostic_level")
record("capture_time", "Captured context survives reset; a bare Template constructed inside the scope does not acquire metadata automatically")

@Sensitivity(Level.OPERATOR)
async def decorated():
    return CURRENT.get()

async def async_probe():
    gate = asyncio.Event()
    async def child():
        await gate.wait()
        return CURRENT.get()
    with CURRENT.set(Level.OPERATOR):
        task = asyncio.create_task(child())
    gate.set()
    assert await task is Level.OPERATOR
    assert CURRENT.get() is Level.PUBLIC
    assert await decorated() is Level.PUBLIC

asyncio.run(async_probe())
record("async_context", "A child task retains creation context after parent reset; a plain ContextDecorator around async def does not cover coroutine execution")

monitor_seen = []
tool = next(i for i in range(6) if sys.monitoring.get_tool(i) is None)
def on_raise(code, offset, error):
    if CURRENT.get() is Level.OPERATOR:
        monitor_seen.append((type(error).__name__, id(error)))

sys.monitoring.use_tool_id(tool, "sensitivity-experiment")
try:
    sys.monitoring.register_callback(tool, sys.monitoring.events.RAISE, on_raise)
    sys.monitoring.set_events(tool, sys.monitoring.events.RAISE)
    with CURRENT.set(Level.OPERATOR):
        try:
            int("not-an-int")
        except ValueError as error:
            raised_id = id(error)
    assert ("ValueError", raised_id) in monitor_seen
finally:
    sys.monitoring.free_tool_id(tool)
record("monitoring_raise", "sys.monitoring RAISE observes a C-origin ValueError caught inside the sensitive scope without changing its exception type")

class MaskedString(str):
    def __repr__(self): return "[withheld]"
    def __str__(self): return "[withheld]"

string_value = MaskedString(canary)
assert canary in json.dumps(string_value)
assert type(string_value + "!") is str
record("string_subclass", "Overriding str/repr on a str subclass does not stop JSON exposing its underlying text; concatenation loses the subclass")

@dataclass
class Config:
    path: Annotated[str, Level.OPERATOR]

config = Config(canary)
assert get_type_hints(Config, include_extras=True)["path"].__metadata__ == (Level.OPERATOR,)
assert type(config.path) is str
assert t"{config.path}".values == (canary,)
record("annotated_field", "Annotated metadata is discoverable on the schema but does not travel with the extracted plain-string value")

factory = logging.getLogRecordFactory()
def capture_factory(*args, **kwargs):
    item = factory(*args, **kwargs)
    item.sensitivity = CURRENT.get()
    return item
logging.setLogRecordFactory(capture_factory)
try:
    with CURRENT.set(Level.OPERATOR):
        captured = logging.getLogRecordFactory()("probe", logging.INFO, __file__, 1, "message", (), None)
    assert CURRENT.get() is Level.PUBLIC and captured.sensitivity is Level.OPERATOR
finally:
    logging.setLogRecordFactory(factory)
record("logging_factory_context", "A LogRecord factory snapshots the emitting context before reset or queueing; a late formatter need not inspect ambient context")

class ClosedException(Exception):
    def __setattr__(self, name, value):
        raise TypeError("metadata assignment denied")

closed = ClosedException("original")
try:
    with Sensitivity(Level.OPERATOR):
        raise closed
except TypeError as replacement:
    assert replacement.__context__ is closed
else:
    raise AssertionError("The deliberately naive context unexpectedly handled metadata failure")
finally:
    # The deliberately naive __exit__ also skipped reset when assignment failed.
    CURRENT.set(Level.PUBLIC)
record("naive_scope_failure", "Blindly assigning metadata in __exit__ can replace the escaping exception and skip context reset; a real scope needs finally-reset and non-destructive capture")

def exception_loop(count):
    for _ in range(count):
        try:
            raise ValueError("expected probe rejection")
        except ValueError:
            pass

def timed():
    start = time.perf_counter()
    exception_loop(20000)
    return time.perf_counter() - start

baseline = statistics.median(timed() for _ in range(3))
def minimal_callback(code, offset, error):
    CURRENT.get()

sys.monitoring.use_tool_id(tool, "sensitivity-timing-experiment")
try:
    sys.monitoring.register_callback(tool, sys.monitoring.events.RAISE, minimal_callback)
    sys.monitoring.set_events(tool, sys.monitoring.events.RAISE)
    monitored = statistics.median(timed() for _ in range(3))
finally:
    sys.monitoring.free_tool_id(tool)
record("monitoring_microbenchmark", {"raises_per_trial": 20000, "median_of_trials": 3,
    "baseline_seconds": round(baseline, 6), "callback_seconds": round(monitored, 6),
    "ratio": round(monitored / baseline, 2),
    "limit": "Synthetic raise-heavy loop; callback only reads ContextVar; not a provider throughput estimate"})

print(json.dumps({"python": sys.version.split()[0], "experiments": len(results),
                  "scope": "language feasibility and negative witnesses; not production enforcement", "results": results}, indent=2))
