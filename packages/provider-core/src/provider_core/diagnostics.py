"""Bounded protected operator evidence and owned stderr output.

Moves nmrnet-repro f8e681b94dbfb9ba21b88dad737147e8e7adec7f,
nmrnet_provider/process_reports.py::operator_redactor/failure_evidence,
interpreter.py::redact_credential_fields, and process.py's stderr writers.
Scientific projections remain with the binding; core never imports them.
"""

from provider_core.container_guard import require_container

require_container()

import errno
import json
import os
import socket
import sqlite3
import ssl
import stat
import sys
import traceback
import pathlib
from builtins import BaseExceptionGroup
from collections import deque

from provider_core.failure_projection import owned_details as core_owned_details
from provider_core.failure_projection import owned_relationships as core_owned_relationships
from provider_core.diagnostic_text import redact_credential_fields
from provider_core.process_wire import decoded_error_evidence, exception_notes
from provider_core.payload import PayloadRejected
from provider_core.type_requirements import require_type

# Bound protected failure-graph traversal and diagnostic output.
# repo-check: allow-module-constant
_MAX_FAILURE_NODES = 64


class DiagnosticOutputRefused(ValueError):
    """Code-owned output limits or incomplete writes, without private payloads."""


def describe_core_failure(error, text, diagnostic_window):
    """Provide the default three-argument renderer hook for reviewed SDK facts."""

    if type(error) is DiagnosticOutputRefused:
        # diagnostic-flow: allow-message-field-stringification -- This exact output owner authors only byte-count/write refusals for the protected operator graph; proof=packages/provider-core/tests/unit/normative/test_failure_evidence_budget.py::FailureEvidenceBudgetTests.test_required_root_overflow_is_refused_without_replacing_outcome
        return {"message": str(error)}

    if type(error) is PayloadRejected:
        # Field paths can contain submitted keys; the snapshot owns their INPUT policy.
        return {"diagnostic": error.retained_diagnostic(), "code": error.code.value}

    return core_owned_details(error)


def operator_redactor(*, secrets):
    """Share known-secret spellings and credential-field scrubbing across sinks."""

    spellings = {
        spelling
        for secret in secrets
        for spelling in (secret, repr(secret)[1:-1], json.dumps(secret)[1:-1])
        if spelling
    }

    spellings = sorted(spellings, key=len, reverse=True)

    def redact(text):
        for secret in spellings:
            text = text.replace(secret, "[redacted]")

        return redact_credential_fields(text)

    return redact


# silent-defaults: allow-contract -- Core uses its canonical projections; scientific bindings supply their own reviewed details and relationships without moving scientific imports into core.
def failure_evidence(
    error,
    *,
    secrets,
    describe_owner=describe_core_failure,
    owner_relationships=core_owned_relationships,
    reporting=None,
):
    """Retain a bounded causal graph and safe current facts for the private operator.

    describe_owner(error, text, diagnostic_window) returns reviewed scalar facts;
    it is distinct from the one-argument owned_details(error) projection.
    Those facts use OPERATOR, except job_ref and execution_attempt_ref use
    INPUT. Returned snapshots keep their category projection. Decoded remote
    messages and exception notes require EXTERNAL permission. Graph identity
    remains available even when all detail categories are disabled.
    """

    from provider_core.diagnostic_reporting import ReportingSettings

    if reporting is None:
        reporting = ReportingSettings.load()

    secrets = tuple(secrets)

    return _failure_evidence(
        error,
        secrets=secrets,
        describe_owner=describe_owner,
        owner_relationships=owner_relationships,
        diagnostic_text=str,
        reporting=reporting,
    )


def _failure_evidence(error, *, secrets, describe_owner, owner_relationships, diagnostic_text, reporting):
    """Snapshot reviewed facts once; mark only expendable diagnostic prose."""
    redact = operator_redactor(secrets=secrets)

    def text(value, maximum):
        redacted = redact(value)

        return redacted if len(redacted) <= maximum else redacted[:maximum] + "[truncated]"

    def diagnostic_window(value):
        diagnostic = redact(value)

        return {
            "head": diagnostic_text(diagnostic[:4096]),
            "tail": diagnostic_text(diagnostic[-4096:] if len(diagnostic) > 8192 else diagnostic[4096:]),
            "omitted_characters": max(0, len(diagnostic) - 8192),
        }

    def relationships(current):
        yield ("cause", current.__cause__)
        yield ("context", current.__context__)
        yield from owner_relationships(current)

        if isinstance(current, BaseExceptionGroup):
            for member in current.exceptions:
                yield ("group member", member)

    def describe(current, remaining, seen):
        # Return the unused budget to the caller so siblings and nested owner
        # diagnostics share one traversal limit without hidden mutable state.
        remaining -= 1

        from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitivity, render

        remote = decoded_error_evidence(current) if isinstance(current, BaseException) else None

        if isinstance(current, DiagnosticError) or ((remote is not None) and (remote.diagnostic is not None)):
            from provider_core.diagnostic_reporting import admit_diagnostic

            (current, _) = admit_diagnostic(current, reporting=reporting, diagnostic_secrets=secrets)

        if type(current) is DiagnosticSnapshot:
            # The deployment decides what its private operator logs may show.
            # Job-user and model outputs apply their source checks separately.
            operator_categories = reporting.diagnostic_categories.operator_categories

            # Capture already decided what to retain. The renderer selects what
            # this service report may show, after credential redaction.
            admitted = current.redacted(redact)

            return (
                {
                    "diagnostic_ref": current.occurrence,
                    "exception_type": current.error_type,
                    "message": diagnostic_text(render(admitted, allowed=operator_categories)),
                },
                remaining,
            )

        if id(current) in seen:
            return ({"exception_reference": seen[id(current)]}, remaining)

        identity = seen[id(current)] = len(seen)
        (frames, count) = (deque(maxlen=32), 0)

        for (frame, line) in traceback.walk_tb(current.__traceback__):
            frames.append(
                {
                    "file": diagnostic_text(text(pathlib.Path(frame.f_code.co_filename).name, 128)),
                    "line": line,
                    "function": diagnostic_text(text(frame.f_code.co_name, 128)),
                }
            )

            count += 1

        evidence = {
            "exception_id": identity,
            "exception_type": text(type(current).__name__, 128),
            "frames": list(frames),
        }

        if count > len(frames):
            evidence["omitted_frame_count"] = count - len(frames)

        projected_fields = {}

        for (owner_fact_name, owner_fact) in describe_owner(current, text, diagnostic_window).items():
            if type(owner_fact) is DiagnosticSnapshot:
                if remaining <= 0:
                    evidence["additional_relationships_omitted"] = True

                    continue

                (owner_fact, remaining) = describe(owner_fact, remaining, seen)

                projected_fields[owner_fact_name] = owner_fact
            elif type(owner_fact) is str:
                owner_fact = text(owner_fact, 1024)

                if owner_fact_name == "message":
                    owner_fact = diagnostic_text(owner_fact)

            evidence[owner_fact_name] = owner_fact

        remote = decoded_error_evidence(current)

        if remote is not None:
            evidence["remote_type"] = text(remote.original_type, 128)
            evidence["message"] = diagnostic_text(text(remote.message, 1024))

            evidence["remote_kind"] = remote.kind

            if remote.code is not None:
                evidence["remote_code"] = text(remote.code, 2048)

            evidence["remote_frames"] = [
                {
                    "file": diagnostic_text(text(file, 128)),
                    "function": diagnostic_text(text(function, 128)),
                    "line": line,
                }
                for (file, function, line) in remote.frames
            ]

            evidence["remote_frames_omitted"] = remote.frames_omitted

        if remote is not None:
            (notes, notes_omitted) = (remote.notes, remote.notes_omitted)
        else:
            (notes, notes_omitted) = exception_notes(current)

        if notes:
            # todo: Review scientific note schemas; redact credentials before
            # display, but never treat note text as outcome or retry authority.
            evidence["notes"] = [diagnostic_text(text(note, 2048)) for note in notes]

        if notes_omitted:
            evidence["notes_omitted"] = True

        if isinstance(current, OSError) and (type(current.errno) is int):
            evidence["errno"] = current.errno

            if (
                (current.errno in errno.errorcode) and
                (
                    not isinstance(current, (ssl.SSLError, socket.gaierror, socket.herror))
                )
            ):
                evidence["reason"] = os.strerror(current.errno)

        if type(current) is SystemExit:
            code = current.code

            if code is None:
                evidence["system_exit_code"] = None
            elif (type(code) in (int, bool)) and ((-(2**63)) <= code < (2**63)):
                evidence["system_exit_code"] = code
            else:
                evidence["system_exit_code_omitted"] = True

        if isinstance(current, sqlite3.Error):
            # Native result identity excludes SQL, paths and exception text.
            # https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Error
            code = getattr(current, "sqlite_errorcode", None)

            name = getattr(current, "sqlite_errorname", None)

            if type(code) is int:
                evidence["sqlite_errorcode"] = code

            if type(name) is str:
                evidence["sqlite_errorname"] = text(name, 128)

        if isinstance(current, ssl.SSLCertVerificationError):
            verification_code = getattr(current, "verify_code", None)

            if type(verification_code) is int:
                evidence["certificate_verification_code"] = verification_code

        # Native evidence retains its graph and identity, but is not exempt
        # from destination policy. Reviewed owner facts are operational;
        # source identifiers are INPUT and unclassified prose is EXTERNAL.
        # Nested snapshots have already applied their own category projection.
        operator_categories = reporting.diagnostic_categories.operator_categories

        for fact_name in tuple(evidence):
            if fact_name in {"exception_id", "exception_type"}:
                continue

            # A native field may replace a same-named owner fact. Only the
            # actual projected snapshot, not its former field name, is exempt.
            if (fact_name in projected_fields) and (evidence[fact_name] is projected_fields[fact_name]):
                continue

            if fact_name in {"job_ref", "execution_attempt_ref"}:
                category = Sensitivity.INPUT
            elif (fact_name in {"notes", "notes_omitted"}) or ((fact_name == "message") and (remote is not None)):
                category = Sensitivity.EXTERNAL
            else:
                category = Sensitivity.OPERATOR

            if category not in operator_categories:
                del evidence[fact_name]

        children = []

        for (relationship, child) in relationships(current):
            if child is None:
                continue

            if remaining <= 0:
                evidence["additional_relationships_omitted"] = True

                break

            relationship_text = (
                text(relationship, 128) if Sensitivity.OPERATOR in operator_categories else "related failure"
            )

            (child_evidence, remaining) = describe(child, remaining, seen)

            children.append({"relationship": relationship_text, "failure": child_evidence})

        if children:
            evidence["relationships"] = children

        return (evidence, remaining)

    (evidence, _) = describe(error, _MAX_FAILURE_NODES, {})

    return evidence


class _DiagnosticText(str):
    """Mark redacted prose whose length may yield to the complete record budget."""


# silent-defaults: allow-contract -- Use the same reviewed owner hooks as failure_evidence, without importing scientific bindings.
def failure_evidence_json(
    evidence,
    *,
    secrets,
    maximum_bytes,
    describe_owner=describe_core_failure,
    owner_relationships=core_owned_relationships,
    reporting=None,
):
    """Encode one complete evidence root, projecting exception leaves to fit.

    The binding supplies already-safe JSON facts with original exceptions at
    diagnostic leaves. Required root facts are neither redacted nor shortened.
    Required facts, outcomes, codes, node identities and causal edges are retained.
    Only reviewed messages and traceback locations may be shortened, after full
    redaction, with an explicit truncation marker. Owner hooks run once per graph.

    The byte budget covers the entire compact UTF-8 JSON record, including keys,
    escaping and multiple independent failures. If required facts and graph
    structure alone exceed it, refuse output rather than invent an outcome or
    discard a failure. Original exceptions and resource ownership are unchanged.
    Existing failure_evidence remains a character-bounded graph projection;
    callers needing an aggregate byte guarantee should use this root encoder.
    """
    from provider_core.diagnostic_reporting import ReportingSettings

    if reporting is None:
        reporting = ReportingSettings.load()

    require_type(maximum_bytes, int)

    if not (0 < maximum_bytes):
        raise ValueError(f"{maximum_bytes=} should be positive")

    # Materialize secret iterators once so every graph receives the same policy
    secrets = list(secrets)

    def project(fact):
        if isinstance(fact, BaseException):
            return _failure_evidence(
                fact,
                secrets=secrets,
                describe_owner=describe_owner,
                owner_relationships=owner_relationships,
                diagnostic_text=_DiagnosticText,
                reporting=reporting,
            )

        if type(fact) is dict:
            return {name: project(member) for (name, member) in fact.items()}

        if type(fact) is list:
            return [project(member) for member in fact]

        return fact

    projected = project(evidence)

    def shorten(fact, characters):
        if type(fact) is _DiagnosticText:
            marker = "[truncated]"

            if (len(fact) <= characters) or (len(fact) <= len(marker)):
                return str(fact)

            # Including the marker in the allowance makes encoded size monotone
            return fact[: max(0, characters - len(marker))] + marker

        if type(fact) is dict:
            return {name: shorten(member, characters) for (name, member) in fact.items()}

        if type(fact) is list:
            return [shorten(member, characters) for member in fact]

        return fact

    def encode(characters):
        encoded_text = json.dumps(
            shorten(projected, characters),
            # Wire strings with lone surrogates remain representable JSON escapes
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )

        return encoded_text.encode("utf-8")

    # Prose is already locally bounded to at most the 4096-character window
    full = encode(4096)

    if len(full) <= maximum_bytes:
        return full

    minimum = encode(0)
    minimum_bytes = len(minimum)

    if not (minimum_bytes <= maximum_bytes):
        raise DiagnosticOutputRefused(f"{minimum_bytes=} should be at most {maximum_bytes=} to retain required evidence")

    # Search captured text only; never re-observe owners or rerun their hooks
    (lower, upper, fitting_bytes) = (0, 4095, minimum)

    while lower <= upper:
        characters = (lower + upper) // 2
        candidate = encode(characters)

        if len(candidate) <= maximum_bytes:
            fitting_bytes = candidate
            lower = characters + 1
        else:
            upper = characters - 1

    return fitting_bytes


def write_stderr(content):
    """Attempt one nonblocking stderr write without changing later writer policy.

    The process owns this descriptor on its event-loop thread; no await occurs
    while flags differ. Full pipes cannot block retirement. Callers retain failed
    output in memory and never start a logging task or write a fallback file.
    """
    descriptor = sys.stderr.fileno()
    blocking = os.get_blocking(descriptor)

    try:
        os.set_blocking(descriptor, False)
        written = os.write(descriptor, content)

        if written != len(content):
            raise DiagnosticOutputRefused(f"Cannot finish stderr diagnostic output: wrote {written=} of {len(content)=} bytes.")
    finally:
        os.set_blocking(descriptor, blocking)


def write_notice(content):
    """Keep pipe notices atomic so a rejected record cannot corrupt the next one."""
    descriptor = sys.stderr.fileno()

    if stat.S_ISFIFO(os.fstat(descriptor).st_mode):
        atomic_write_limit_bytes = os.fpathconf(descriptor, "PC_PIPE_BUF")
        notice_bytes = len(content)

        if not (notice_bytes <= atomic_write_limit_bytes):
            raise DiagnosticOutputRefused(f"{notice_bytes=} should be at most {atomic_write_limit_bytes=} for an atomic pipe write")

    write_stderr(content)
