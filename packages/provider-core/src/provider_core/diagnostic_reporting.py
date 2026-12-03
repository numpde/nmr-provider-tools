"""Bind one captured occurrence to its actual Attempt before output projection.

The execution owner supplies its verified acknowledgement, not caller-authored
Job strings. This is an internal provider authority boundary, not an ACL service.
Only root-owned INPUT origins are admitted; a wrapper never adopts another
read's cause. Deployment settings choose the categories admitted to each sink.
"""

from provider_core.container_guard import require_container

require_container()

from dataclasses import dataclass, field, replace
import os
import re
import stat
import sys

from nmr_diagnostics import DiagnosticCodec, DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, project, render, sensitivity, snapshot

from provider_core.attempt_record import AcknowledgedAttempt, MAX_EVIDENCE_BYTES, ProtectedEvidence
from provider_core.diagnostic_text import redact_credential_fields
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.attempt_request import MAX_OUTCOME_TEXT_CHARACTERS
from provider_core.validation.upstream.nmr.v1.failure_diagnostic import MAX_FAILURE_DIAGNOSTIC_BYTES, require_failure_diagnostic


@dataclass(frozen=True, slots=True)
class DiagnosticSettings:
    """Choose the details operators and Job readers may see in this process.

    Categories describe the contents of a value; they are not increasing
    verbosity levels. Selecting INPUT still requires the output boundary to
    establish which source the reader may access. SECRET is never rendered.
    """

    operator: frozenset[Sensitivity] = frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT, Sensitivity.OPERATOR})
    job: frozenset[Sensitivity] = frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT})

    @classmethod
    def from_config(cls, config):
        """Read both destination lists, rejecting unknown names and secrets.

        An empty list hides classified values for that destination; code-owned
        literal explanations and diagnostic references can still appear.
        """
        if type(config) is not dict or set(config) != {"operator", "job"}:
            raise ValueError("Cannot configure diagnostics: supply exactly operator and job category lists")

        categories = {}
        allowed = {level.name.lower(): level for level in Sensitivity if level is not Sensitivity.SECRET}

        for destination, names in config.items():
            if type(names) is not list or any(type(name) is not str or name not in allowed for name in names):
                raise ValueError(f"Cannot configure diagnostics.{destination}: use a list containing public, input, operator or external; secrets cannot be enabled")
            categories[destination] = frozenset(allowed[name] for name in names)

        return cls(**categories)


# The entrypoint configures this process before starting provider resources.
# Providers that do not configure it retain the existing disclosure defaults.
_settings = DiagnosticSettings()
_capture_redactor = redact_credential_fields


def configure_diagnostics(config, *, secrets=()):
    """Set this process's disclosure rules and known credential spellings.

    Call before provider resources start. This replaces process-wide settings;
    it is not a per-Job override or a synchronized live-reload operation.
    Invalid configuration leaves the previous settings and redactor intact.
    """
    from provider_core.diagnostics import operator_redactor

    settings = DiagnosticSettings.from_config(config)
    redactor = operator_redactor(secrets=secrets)

    global _settings, _capture_redactor
    _settings = settings
    _capture_redactor = redactor


def diagnostic_settings() -> DiagnosticSettings:
    """Return the current settings; callers cannot mutate the returned value."""
    return _settings


def _owned_native_details(error):
    """Preserve the existing exact SDK owner facts without admitting raw prose.

    Operational fields keep their OPERATOR label; the destination settings
    decide whether to show them. Source references keep their INPUT label
    without inventing an origin. Endpoint response text is excluded here;
    ordinary exception arguments are captured separately as EXTERNAL.
    """
    from provider_core.failure_projection import owned_details

    facts = owned_details(error, include_message=False)

    if not facts:
        return None

    operational = []
    source_references = []

    for name, value in facts.items():
        if (name == "message") or (name.startswith("endpoint_error_") and (name != "endpoint_error_unverified")):
            continue

        if name in {"job_ref", "execution_attempt_ref"}:
            source_references.append((name, value))
        else:
            operational.append((name, value))

    if (not operational) and (not source_references):
        return None

    operator_facts = Sensitive(tuple(operational), Sensitivity.OPERATOR)
    source_facts = Sensitive(tuple(source_references), Sensitivity.INPUT)

    return t"{operator_facts=}; {source_facts=}"


def admit_diagnostic(error: BaseException | DiagnosticSnapshot) -> tuple[DiagnosticSnapshot, ProtectedEvidence]:
    """Capture failure evidence, removing credentials before retaining bytes.

    Keep external text if either configured destination needs it. Each output
    later applies its own category list, so retaining a value does not publish
    it to every reader. Already discarded text cannot be recovered here.
    Capture failure supplements an already-declared scientific outcome with an
    explicit unavailable diagnostic. It does not choose another outcome code.
    """

    if not ((type(error) is DiagnosticSnapshot) or isinstance(error, BaseException)):
        raise TypeError("A diagnostic requires an exception or captured snapshot")

    captured = None

    try:
        from provider_core.conversation_errors import ToolRejected
        from provider_core.payload import PayloadRejected

        if type(error) is DiagnosticSnapshot:
            captured = error
        elif type(error) is PayloadRejected:
            # Its codec-owned message/ref survives even if native cause capture fails.
            captured = error._diagnostic

            captured = error.retained_diagnostic()
        elif type(error) is ToolRejected:
            captured = error.retained_diagnostic()
        elif isinstance(error, BaseException):
            from provider_core.process_wire import decoded_error_evidence
            retained = decoded_error_evidence(error)

            if (retained is not None) and (retained.diagnostic is not None):
                captured = retained.diagnostic
            else:
                # The existing exact-type owner registry supplies relationships
                # such as interpreter visits. No arbitrary attribute graph walks.
                from provider_core.failure_projection import owned_relationships

                captured = snapshot(
                    error,
                    related=lambda current: (child for _, child in owned_relationships(current) if child is not None),
                    details=_owned_native_details,
                )

        captured = captured.redacted(
            _capture_redactor,
            drop_external_text=Sensitivity.EXTERNAL not in (_settings.operator | _settings.job),
        )
        encoded = DiagnosticCodec().encode(captured)
        evidence = ProtectedEvidence(DiagnosticCodec.format, encoded)
    except Exception as capture_error:
        original = captured

        with sensitivity(Sensitivity.PUBLIC):
            failure_type = Sensitive(type(capture_error).__name__, Sensitivity.OPERATOR)
            captured = DiagnosticSnapshot.from_message(t"Diagnostic capture unavailable: {failure_type=}")

        captured = replace(captured, omitted=True)

        if (type(original) is DiagnosticSnapshot) and (type(original.occurrence) is str) and re.fullmatch(r"[0-9a-f]{32}", original.occurrence):
            captured = replace(captured, occurrence=original.occurrence)

        encoded = DiagnosticCodec().encode(captured)
        evidence = ProtectedEvidence(DiagnosticCodec.format, encoded)

    return (captured, evidence)


def _bounded_text(text: str, *, suffix: str, maximum: int) -> str:
    # Bound only an already-admitted view. The suffix preserves identity and
    # makes output reduction explicit without changing science completeness.
    if len(text) + len(suffix) <= maximum:
        return text + suffix

    marker = "\n[diagnostic details omitted]"
    available = maximum - len(marker) - len(suffix)

    if not (available >= 0):
        raise ValueError("Diagnostic output allowance cannot hold its required identity")

    return text[:available] + marker + suffix


@dataclass(frozen=True, slots=True, init=False)
class AttemptDiagnostic:
    """One occurrence bound to a verified execution's source and provider scope.

    Binding follows the SDK's retained batch-participant routing. It is a source
    declaration by that informed owner, not a grant from the sensitivity enum.
    Reuse against another Job/Attempt is rejected before projection or output.
    """

    record: AcknowledgedAttempt = field(repr=False)
    error: DiagnosticSnapshot = field(repr=False)
    secrets: tuple[str, ...] = field(repr=False)
    settings: DiagnosticSettings = field(repr=False)

    def __init__(self, record: AcknowledgedAttempt, error: DiagnosticSnapshot, *, secrets: tuple[str, ...] = ()):
        """Bind the error and current settings to this verified Attempt.

        Later process configuration changes do not alter this report's selected
        destinations. Source ownership is checked again when it is rendered.
        """
        require_type(record, AcknowledgedAttempt)
        require_type(error, DiagnosticSnapshot)
        object.__setattr__(self, "record", record)
        object.__setattr__(self, "error", error)
        object.__setattr__(self, "secrets", secrets)
        object.__setattr__(self, "settings", diagnostic_settings())

    def _redact(self, text: str) -> str:
        from provider_core.diagnostics import operator_redactor

        return operator_redactor(secrets=self.secrets)(text)

    def _require_owner(self, record: AcknowledgedAttempt):
        require_type(record, AcknowledgedAttempt)
        actual = (record.start.scope, record.start.input.job_ref, record.admission.execution_attempt_ref)
        expected = (self.record.start.scope, self.record.start.input.job_ref, self.record.admission.execution_attempt_ref)

        if not (actual == expected):
            raise ValueError("Cannot project a diagnostic under another Job, provider or Attempt")

    def _origins(self) -> frozenset[str]:
        return frozenset() if self.error.origin is None else frozenset({self.error.origin})

    def job_text(self, record: AcknowledgedAttempt, *, summary: str, maximum_characters: int = MAX_OUTCOME_TEXT_CHARACTERS) -> str:
        """Produce the existing v1 API's useful, bounded source-authorized view."""
        self._require_owner(record)
        admitted = self.error.redacted(self._redact, drop_external_text=Sensitivity.EXTERNAL not in self.settings.job)
        details = render(admitted, allowed=self.settings.job, origins=self._origins())
        diagnostic_ref = self.error.occurrence
        suffix = "\n" + f"{diagnostic_ref=}"
        text = self._redact(summary) + "\n" + details

        # v1 admits Unicode scalars without NUL. Preserve readable escapes
        # rather than letting malformed authored prose prevent terminalization.
        text = "".join((ascii(character)[1:-1] if (character == "\x00") or (0xD800 <= ord(character) <= 0xDFFF) else character) for character in text)

        return _bounded_text(text, suffix=suffix, maximum=min(maximum_characters, MAX_OUTCOME_TEXT_CHARACTERS))

    def job_diagnostic(self, record: AcknowledgedAttempt) -> dict:
        """Freeze the same occurrence as an admitted, bounded API view."""
        self._require_owner(record)
        admitted = self.error.redacted(self._redact, drop_external_text=Sensitivity.EXTERNAL not in self.settings.job)
        document = project(
            admitted, allowed=self.settings.job,
            origins=self._origins(), maximum_bytes=MAX_FAILURE_DIAGNOSTIC_BYTES - 64,
        )
        document["schema_id"] = "nmr.failure_diagnostic.v1"
        require_failure_diagnostic(document)
        return document

    def unavailable_job_diagnostic(self, record: AcknowledgedAttempt) -> dict:
        """Keep outcome identity after the execution owner retains a projection failure."""
        self._require_owner(record)
        document = {"schema_id": "nmr.failure_diagnostic.v1", "root": 0, "nodes": [{
            "occurrence": self.error.occurrence, "error_type": None,
            "origin": None, "message": ["Structured diagnostic projection unavailable"],
            "cause": None, "context": None, "children": [], "omitted": True,
        }]}
        require_failure_diagnostic(document)
        return document

    def operator_payload(self, record: AcknowledgedAttempt, *, summary: str, code: str, maximum_bytes: int) -> bytes:
        """Project approved facts for the provider's private diagnostic stream."""
        self._require_owner(record)
        diagnostic_ref = self.error.occurrence
        job_ref = record.start.input.job_ref
        attempt_ref = record.admission.execution_attempt_ref
        header = self._redact(f"{diagnostic_ref=}; {job_ref=}; {attempt_ref=}; {code=}\n")
        admitted = self.error.redacted(self._redact, drop_external_text=Sensitivity.EXTERNAL not in self.settings.operator)
        details = render(admitted, allowed=self.settings.operator, origins=self._origins())
        payload = (header + self._redact(summary) + "\n" + details + "\n").encode("utf-8", errors="backslashreplace")

        if len(payload) <= maximum_bytes:
            return payload

        suffix = b"\n[diagnostic details omitted]\n"
        available = maximum_bytes - len(suffix)

        if not (available >= len(header.encode("utf-8"))):
            raise ValueError("Diagnostic output allowance cannot hold its required identity")

        return payload[:available].decode("utf-8", errors="ignore").encode("utf-8") + suffix

    def emit_operator(self, record: AcknowledgedAttempt, *, summary: str, code: str) -> None:
        """Use the existing bounded stderr owner independently of log verbosity."""
        from provider_core.diagnostics import write_notice

        descriptor = sys.stderr.fileno()
        maximum_bytes = os.fpathconf(descriptor, "PC_PIPE_BUF") if stat.S_ISFIFO(os.fstat(descriptor).st_mode) else MAX_EVIDENCE_BYTES

        write_notice(self.operator_payload(record, summary=summary, code=code, maximum_bytes=maximum_bytes))
