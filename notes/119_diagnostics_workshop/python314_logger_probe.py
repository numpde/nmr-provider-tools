"""Executable logger design witnesses; synthetic data, not production code.

Run using the same offline CPython 3.14 image as the sensitivity probe.
Each assertion tests a specific mechanism or counterexample, not a full policy.
"""
import asyncio
from contextlib import redirect_stderr
from contextvars import ContextVar
from dataclasses import dataclass
import io
import json
import logging
from logging.handlers import QueueHandler
import queue
from string.templatelib import Template
import sys

CANARY = "SYNTHETIC_OPERATOR_PATH"
results = []


def observed(case, evidence):
    results.append({"case": case, "observed": evidence})


class Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def logger(name="probe"):
    result = logging.Logger(name, logging.DEBUG)
    result.propagate = False
    return result


original_factory = logging.getLogRecordFactory()
factory_calls = []


def factory(*args, **kwargs):
    factory_calls.append(kwargs)
    return original_factory(*args, **kwargs)


logging.setLogRecordFactory(factory)
try:
    log = logger()
    log.setLevel(logging.ERROR)
    evaluated = []

    def expensive():
        evaluated.append(True)
        return 42

    log.debug(t"Observed {expensive()}")
    assert evaluated == [True] and factory_calls == []
    observed("disabled_before_factory", "Disabled DEBUG skips record factory, but t-string expressions have already executed")

    log.setLevel(logging.DEBUG)
    collector = Collect()
    log.addHandler(collector)
    log.info("message", extra={"source": "source-A"})
    assert factory_calls == [{}] and collector.records[-1].source == "source-A"
    observed("extra_after_factory", "Per-call extra reaches the record after factory invocation; factory kwargs did not contain source")
finally:
    logging.setLogRecordFactory(original_factory)

log = logger()
collector = Collect()
log.addHandler(collector)
bound = logging.LoggerAdapter(log, {"source": "source-A"})
bound.info("message", extra={"source": "source-B", "count": 2})
assert collector.records[-1].source == "source-A" and not hasattr(collector.records[-1], "count")
merged = logging.LoggerAdapter(log, {"source": "source-A"}, merge_extra=True)
merged.info("message", extra={"source": "source-B", "count": 2})
assert collector.records[-1].source == "source-B"
observed("adapter_merge", "Default adapter drops call extra; merge_extra=True lets call extra override bound source. Neither mode proves ownership")

parent = logger("parent")
parent.setLevel(logging.CRITICAL)
parent.addFilter(lambda record: False)
collector = Collect()
parent.addHandler(collector)
child = logger("parent.child")
child.parent = parent
child.propagate = True
child.info("child message")
assert len(collector.records) == 1
observed("ancestor_filter", "Propagated child record bypassed parent logger filter and parent logger severity; parent handler still received it")

try:
    raise ValueError(CANARY)
except ValueError:
    exception_record = logging.LogRecord("probe", logging.ERROR, __file__, 1, "Failed", (), sys.exc_info())


class PublicFormatter(logging.Formatter):
    def formatException(self, exc_info):
        return "[exception withheld]"


operator_output = logging.Formatter("%(message)s").format(exception_record)
public_output = PublicFormatter("%(message)s").format(exception_record)
assert CANARY in operator_output and CANARY in public_output
observed("cached_exception_text", "First formatter cached exception text on the shared record; subsequent public formatter reused private text without calling its own exception renderer")

log = logger()
public = Collect()
operator = Collect()


def replace_for_public(record):
    replacement = logging.makeLogRecord(record.__dict__.copy())
    replacement.msg = "[withheld]"
    replacement.args = ()
    return replacement


public.addFilter(replace_for_public)
log.addHandler(public)
log.addHandler(operator)
log.error(CANARY)
assert public.records[0].msg == "[withheld]" and operator.records[0].msg == CANARY
assert public.records[0] is not operator.records[0]
observed("replacement_handler_filter", "Python 3.14 handler filter returning a replacement LogRecord isolates that handler's top-level projection")

pending = queue.Queue()
queued = QueueHandler(pending)
metadata = {"members": ["first"]}
item = logging.LogRecord("probe", logging.INFO, __file__, 1, t"Path {CANARY}", (), None)
item.metadata = metadata
prepared = queued.prepare(item)
metadata["members"].append("later")
assert CANARY in prepared.msg and prepared.metadata["members"] == ["first", "later"]
observed("queue_prepare", "Default queue preparation flattened Template to exposing repr and shallow-copied record; nested metadata changed after preparation")

log = logger()
broken = logging.StreamHandler(io.StringIO())
broken.setFormatter(logging.Formatter("%(absent_field)s"))
log.addHandler(broken)
stderr = io.StringIO()
prior_raise = logging.raiseExceptions
logging.raiseExceptions = True
try:
    with redirect_stderr(stderr):
        log.error(t"Path {CANARY}")
finally:
    logging.raiseExceptions = prior_raise
assert CANARY in stderr.getvalue()
observed("handler_error_fallback", "Default handler formatting-error report wrote the raw Template canary to stderr when raiseExceptions=True")

stderr = io.StringIO()
with redirect_stderr(stderr):
    logger("unconfigured").warning(t"Path {CANARY}")
assert CANARY in stderr.getvalue()
observed("last_resort", "Unconfigured standalone logger used lastResort and exposed raw Template representation to stderr")

pending = queue.Queue(maxsize=1)
pending.put("already full")


class CountQueueFailure(QueueHandler):
    failures = 0

    def handleError(self, record):
        self.failures += 1


handler = CountQueueFailure(pending)
log = logger()
log.addHandler(handler)
returned = log.error("required failure")
assert returned is None and handler.failures == 1 and pending.qsize() == 1
observed("queue_full", "Bounded queue discarded new event through handler error path; log.error returned None, no admission receipt")

# Small positive witness. It intentionally supports only a closed set of values,
# not arbitrary objects, formatting, causes, permissions or actual API delivery.
@dataclass(frozen=True, repr=False)
class Sensitive:
    value: str
    category: str

    def __repr__(self):
        return "<protected>"


@dataclass(frozen=True)
class Field:
    value: str | int | tuple[int, ...]
    category: str


@dataclass(frozen=True, repr=False)
class Captured:
    occurrence: str
    source: str
    literals: tuple[str, ...]
    fields: tuple[Field, ...]

    def __repr__(self):
        return f"Captured(occurrence={self.occurrence!r})"


def capture(template, *, source):
    fields = []
    for part in template.interpolations:
        assert part.conversion is None and part.format_spec == ""
        value = part.value
        category = "INPUT"
        if type(value) is Sensitive:
            category, value = value.category, value.value
        if type(value) is list and all(type(item) is int for item in value):
            value = tuple(value)
        elif type(value) not in (str, int):
            raise TypeError("Unsupported probe value")
        fields.append(Field(value, category))
    return Captured("synthetic-occurrence-1", source, template.strings, tuple(fields))


def project(item, allowed):
    text = item.literals[0]
    withheld = 0
    for field, literal in zip(item.fields, item.literals[1:]):
        if field.category in allowed:
            text += str(field.value)
        else:
            text += "[withheld]"
            withheld += 1
        text += literal
    return {"occurrence": item.occurrence, "message": text, "withheld": withheld}


location = Sensitive(CANARY, "OPERATOR")
counts = [6144, 6139]
item = capture(t"Cannot decode {location}: expected/actual points {counts}.", source="source-A")
counts.append(9999)
job_view = project(item, {"INPUT"})
operator_view = project(item, {"INPUT", "OPERATOR"})
assert CANARY not in json.dumps(job_view) and CANARY in operator_view["message"]
assert "6144" in job_view["message"] and "6139" in job_view["message"]
assert "9999" not in operator_view["message"]
assert job_view["occurrence"] == operator_view["occurrence"]
observed("capture_then_project", "One synchronous snapshot preserved counts, isolated later mutation, and produced different permitted views with the same occurrence ID")

wire = json.dumps({"occurrence": item.occurrence, "source": item.source, "literals": item.literals,
                   "fields": [{"value": field.value, "category": field.category} for field in item.fields]})
decoded = json.loads(wire)
assert decoded["fields"][0]["category"] == "OPERATOR" and decoded["source"] == "source-A"
observed("transport_keeps_classification", "Explicit synthetic evidence encoding preserved category and source, unlike encoding only rendered text; this wire still contains private evidence and requires an admitted channel")

CURRENT = ContextVar("probe_logger_scope", default="outside")


@dataclass(frozen=True)
class Bound:
    source: str


async def context_experiment():
    release = asyncio.Event()
    token = CURRENT.set("source-A")
    bound = Bound("source-A")

    async def child():
        await release.wait()
        return CURRENT.get(), bound.source

    task = asyncio.create_task(child())
    CURRENT.reset(token)
    release.set()
    child_values = await task
    assert CURRENT.get() == "outside" and child_values == ("source-A", "source-A")


asyncio.run(context_experiment())
observed("context_is_not_revocation", "Child task and explicit bound value retained source after parent context reset; scope exit is not revocation of disclosure permission")


async def delayed_capture_experiment():
    async def async_log(template):
        return CURRENT.get(), template

    token = CURRENT.set("source-A")
    pending_call = async_log(t"A diagnostic")
    CURRENT.reset(token)
    captured_context, _ = await pending_call
    assert captured_context == "outside"


asyncio.run(delayed_capture_experiment())
observed("async_capture_timing", "An async logging function called inside a scope but awaited after exit captured the later context; synchronous capture before async delivery avoids that ambiguity")

print(json.dumps({"python": sys.version, "experiments": len(results), "results": results}, indent=2))
