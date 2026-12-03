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
import logging

from nmr_diagnostics import (
    DiagnosticCodec,
    DiagnosticError,
    DiagnosticSnapshot,
    Sensitive,
    Sensitivity,
    project,
    render,
    sensitivity,
    snapshot,
)

from provider_core.attempt_record import AcknowledgedAttempt, MAX_EVIDENCE_BYTES, ProtectedEvidence
from provider_core.diagnostic_text import DEFAULT_LOG_LEVEL, configure_logging, redact_credential_fields
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.nmr.v1.attempt_request import MAX_OUTCOME_TEXT_CHARACTERS

from provider_core.validation.upstream.nmr.v1.failure_diagnostic import (
    MAX_FAILURE_DIAGNOSTIC_BYTES,
    require_failure_diagnostic,
)


@dataclass(frozen=True, slots=True)
class DiagnosticSettings:
    """Choose the details operators, Job readers and models may see.

    Categories describe the contents of a value; they are not increasing
    verbosity levels. Job and model outputs still check which source belongs
    to their Job. Private operator logs follow the deployment's category list.
    SECRET is never rendered.
    """

    # TODO: what are those defaults?
    operator_categories: frozenset[Sensitivity] = frozenset(
        {Sensitivity.PUBLIC, Sensitivity.INPUT, Sensitivity.OPERATOR}
    )

    job_categories: frozenset[Sensitivity] = frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT})
    model_categories: frozenset[Sensitivity] = frozenset({Sensitivity.PUBLIC, Sensitivity.INPUT})

    @classmethod
    def from_config(cls, diagnostics_config):
        """Read the destination lists, rejecting unknown names and secrets.

        An empty list hides classified values for that destination; code-owned
        literal explanations and diagnostic references can still appear.
        """

        destination_categories = {}

        config_allowed_levels = {
            diagnostic_category.name.lower(): diagnostic_category
            for diagnostic_category in Sensitivity
            if diagnostic_category is not Sensitivity.SECRET
        }

        for (destination_name, category_names) in diagnostics_config.items():
            require_type(category_names, list)

            for category_name in category_names:
                require_type(category_name, str)

            if not set(category_names).issubset(config_allowed_levels):
                unexpected_config_names = set(category_names) - config_allowed_levels.keys()

                raise ValueError(f"{unexpected_config_names=} should be empty; {destination_name=}; {tuple(config_allowed_levels)=}")

            destination_categories[destination_name + "_categories"] = frozenset(
                config_allowed_levels[category_name]
                for category_name in category_names
            )

        return cls(**destination_categories)


@dataclass(frozen=True, slots=True)
class ReportingSettings:
    """One process's logging severity and diagnostic destinations.

    The same document can be passed to an owned worker. It contains no keys,
    credentials or source data; a shared service loads its own document.
    """

    logging_level_name: str = DEFAULT_LOG_LEVEL
    diagnostic_categories: DiagnosticSettings = DiagnosticSettings()

    @classmethod
    def from_config(cls, reporting_config):
        """Read [logging] and [diagnostics] from the selected deployment."""
        logging_config = reporting_config["logging"]

        require_type(logging_config, dict)

        if not (set(logging_config) == (logging_field_names := {"level"})):
            raise ValueError(f"{set(logging_config)=} should match {logging_field_names=}")

        logging_level_name = logging_config["level"]

        require_type(logging_level_name, str)

        if not (logging_level_name in (allowed_logging_levels := logging.getLevelNamesMapping())):
            raise ValueError(f"{logging_level_name=} should be one of {tuple(allowed_logging_levels)=}")

        return cls(logging_level_name, DiagnosticSettings.from_config(reporting_config["diagnostics"]))

    def as_config(self):
        """Serialize settings for a child without transferring credentials."""

        return {
            "logging": {"level": self.logging_level_name},
            "diagnostics": {
                destination_name: sorted(
                    diagnostic_category.name.lower()
                    for diagnostic_category in destination_categories
                )
                for (destination_name, destination_categories) in (
                    ("operator", self.diagnostic_categories.operator_categories),
                    ("job", self.diagnostic_categories.job_categories),
                    ("model", self.diagnostic_categories.model_categories),
                )
            },
        }


# The entrypoint configures this process before starting provider resources.
# Providers that do not configure it retain the existing disclosure defaults.
_settings = ReportingSettings()

_capture_redactor = redact_credential_fields


def configure_diagnostics(diagnostics_config, *, diagnostic_secrets=()):
    """Set this process's disclosure rules and known credential spellings.

    Call before provider resources start. This replaces process-wide settings;
    it is not a per-Job override or a synchronized live-reload operation.
    Invalid configuration leaves the previous settings and redactor intact.
    """
    from provider_core.diagnostics import operator_redactor

    configured_categories = DiagnosticSettings.from_config(diagnostics_config)
    credential_redactor = operator_redactor(secrets=diagnostic_secrets)

    global _settings, _capture_redactor
    _settings = replace(_settings, diagnostic_categories=configured_categories)
    _capture_redactor = credential_redactor


def diagnostic_settings() -> DiagnosticSettings:
    """Return the current settings; callers cannot mutate the returned value."""

    return _settings.diagnostic_categories


def reporting_settings() -> ReportingSettings:
    """Return the settings inherited by this process's dedicated workers."""

    return _settings


def configure_reporting(reporting_config, *, diagnostic_secrets=()):
    """Apply one deployment policy before starting owned work.

    Known credentials stay local to this process. Workers inherit only the
    public settings document and scrub any credentials they receive separately.
    """
    from provider_core.diagnostics import operator_redactor

    configured_reporting = ReportingSettings.from_config(reporting_config)
    credential_redactor = operator_redactor(secrets=diagnostic_secrets)

    configure_logging(configured_reporting.logging_level_name)

    global _settings, _capture_redactor
    _settings = configured_reporting
    _capture_redactor = credential_redactor


def _owned_native_details(reported_failure):
    """Preserve the existing exact SDK owner facts without admitting raw prose.

    Operational fields keep their OPERATOR label; the destination settings
    decide whether to show them. Source references keep their INPUT label
    without inventing an origin. Endpoint response text is excluded here;
    ordinary exception arguments are captured separately as EXTERNAL.
    """
    from provider_core.failure_projection import owned_details

    failure_facts = owned_details(reported_failure, include_message=False)

    if not failure_facts:
        return None

    operational_facts = []
    source_references = []

    for (fact_name, fact_value) in failure_facts.items():
        if (
            (fact_name == "message") or
            (
                fact_name.startswith("endpoint_error_") and (fact_name != "endpoint_error_unverified")
            )
        ):
            continue

        if fact_name in {"job_ref", "execution_attempt_ref"}:
            source_references.append((fact_name, fact_value))
        else:
            operational_facts.append((fact_name, fact_value))

    if (not operational_facts) and (not source_references):
        return None

    operator_facts = Sensitive(tuple(operational_facts), Sensitivity.OPERATOR)
    source_facts = Sensitive(tuple(source_references), Sensitivity.INPUT)

    return t"{operator_facts=}; {source_facts=}"


def admit_diagnostic(
    reported_failure: BaseException | DiagnosticSnapshot,
) -> tuple[DiagnosticSnapshot, ProtectedEvidence]:
    """Capture failure evidence, removing credentials before retaining bytes.

    Keep external text if either configured destination needs it. Each output
    later applies its own category list, so retaining a value does not publish
    it to every reader. Already discarded text cannot be recovered here.
    Capture failure supplements an already-declared scientific outcome with an
    explicit unavailable diagnostic. It does not choose another outcome code.
    """

    if not isinstance(reported_failure, BaseException):
        require_type(reported_failure, DiagnosticSnapshot)

    captured_diagnostic = None

    try:
        from provider_core.conversation_errors import ToolRejected
        from provider_core.payload import PayloadRejected

        if type(reported_failure) is DiagnosticSnapshot:
            captured_diagnostic = reported_failure
        elif type(reported_failure) is PayloadRejected:
            # Its codec-owned message/ref survives even if native cause capture fails.
            captured_diagnostic = reported_failure._diagnostic

            captured_diagnostic = reported_failure.retained_diagnostic()
        elif type(reported_failure) is ToolRejected:
            captured_diagnostic = reported_failure.retained_diagnostic()
        elif isinstance(reported_failure, BaseException):
            from provider_core.process_wire import decoded_error_evidence

            remote_evidence = decoded_error_evidence(reported_failure)

            if (remote_evidence is not None) and (remote_evidence.diagnostic is not None):
                captured_diagnostic = remote_evidence.diagnostic
            else:
                # The existing exact-type owner registry supplies relationships
                # such as interpreter visits. No arbitrary attribute graph walks.
                from provider_core.failure_projection import owned_relationships

                captured_diagnostic = snapshot(
                    reported_failure,
                    related=lambda related_failure: (
                        related_cause
                        for (_, related_cause) in owned_relationships(related_failure)
                        if related_cause is not None
                    ),
                    details=_owned_native_details,
                )

        # Decide retention before storing evidence. Output category checks hide
        # values from a reader without destroying the retained diagnostic.
        captured_diagnostic = captured_diagnostic.redacted(
            _capture_redactor,
            drop_external_text=(
                Sensitivity.EXTERNAL
                not in (
                    _settings.diagnostic_categories.operator_categories
                    | _settings.diagnostic_categories.job_categories
                    | _settings.diagnostic_categories.model_categories
                )
            ),
        )

        encoded_diagnostic = DiagnosticCodec().encode(captured_diagnostic)
        protected_diagnostic = ProtectedEvidence(DiagnosticCodec.format, encoded_diagnostic)
    except Exception as capture_error:
        partial_diagnostic = captured_diagnostic

        with sensitivity(Sensitivity.PUBLIC):
            failure_type = Sensitive(type(capture_error).__name__, Sensitivity.OPERATOR)
            captured_diagnostic = DiagnosticSnapshot.from_message(t"Diagnostic capture unavailable: {failure_type=}")

        captured_diagnostic = replace(captured_diagnostic, omitted=True)

        if (
            (type(partial_diagnostic) is DiagnosticSnapshot) and
            (type(partial_diagnostic.occurrence) is str) and
            re.fullmatch(r"[0-9a-f]{32}", partial_diagnostic.occurrence)
        ):
            captured_diagnostic = replace(captured_diagnostic, occurrence=partial_diagnostic.occurrence)

        encoded_diagnostic = DiagnosticCodec().encode(captured_diagnostic)
        protected_diagnostic = ProtectedEvidence(DiagnosticCodec.format, encoded_diagnostic)

    return (captured_diagnostic, protected_diagnostic)


def _bounded_text(*, diagnostic_text: str, identity_suffix: str, max_characters: int) -> str:
    # Bound only an already-admitted view. The suffix preserves identity and
    # makes output reduction explicit without changing science completeness.
    if (len(diagnostic_text) + len(identity_suffix)) <= max_characters:
        return diagnostic_text + identity_suffix

    omission_marker = (
        "\n"
        "[diagnostic details omitted]"
    )

    text_character_budget = max_characters - len(omission_marker) - len(identity_suffix)

    if not (text_character_budget >= 0):
        raise ValueError(f"{text_character_budget=} should be nonnegative to retain the diagnostic identity; {max_characters=}")

    return diagnostic_text[:text_character_budget] + omission_marker + identity_suffix


@dataclass(frozen=True, slots=True, init=False)
class AttemptDiagnostic:
    """One occurrence bound to a verified execution's source and provider scope.

    Binding follows the SDK's retained batch-participant routing. It is a source
    declaration by that informed owner, not a grant from the sensitivity enum.
    Reuse against another Job/Attempt is rejected before projection or output.
    """

    acknowledged_attempt: AcknowledgedAttempt = field(repr=False)
    failure_snapshot: DiagnosticSnapshot = field(repr=False)
    diagnostic_secrets: tuple[str, ...] = field(repr=False)
    disclosure_settings: DiagnosticSettings = field(repr=False)

    def __init__(
        self,
        acknowledged_attempt: AcknowledgedAttempt,
        failure_snapshot: DiagnosticSnapshot,
        *,
        diagnostic_secrets: tuple[str, ...] = (),
    ):
        """Bind the error and current settings to this verified Attempt.

        Later process configuration changes do not alter this report's selected
        destinations. Source ownership is checked again when it is rendered.
        """
        require_type(acknowledged_attempt, AcknowledgedAttempt)
        require_type(failure_snapshot, DiagnosticSnapshot)
        object.__setattr__(self, "acknowledged_attempt", acknowledged_attempt)
        object.__setattr__(self, "failure_snapshot", failure_snapshot)
        object.__setattr__(self, "diagnostic_secrets", diagnostic_secrets)
        object.__setattr__(self, "disclosure_settings", diagnostic_settings())

    def _redact(self, diagnostic_text: str) -> str:
        from provider_core.diagnostics import operator_redactor

        return operator_redactor(secrets=self.diagnostic_secrets)(diagnostic_text)

    def _require_owner(self, acknowledged_attempt: AcknowledgedAttempt):
        require_type(acknowledged_attempt, AcknowledgedAttempt)

        provided_attempt_identity = (
            acknowledged_attempt.start.scope,
            acknowledged_attempt.start.input.job_ref,
            acknowledged_attempt.admission.execution_attempt_ref,
        )

        bound_attempt_identity = (
            self.acknowledged_attempt.start.scope,
            self.acknowledged_attempt.start.input.job_ref,
            self.acknowledged_attempt.admission.execution_attempt_ref,
        )

        if not (provided_attempt_identity == bound_attempt_identity):
            # Rejected ownership must not disclose either Attempt's identifiers.
            raise ValueError("Cannot project a diagnostic under another Job, provider or Attempt")

    def _origins(self) -> frozenset[str]:
        return frozenset() if self.failure_snapshot.origin is None else frozenset({self.failure_snapshot.origin})

    def job_text(
        self,
        acknowledged_attempt: AcknowledgedAttempt,
        *,
        outcome_summary: str,
        maximum_characters: int = MAX_OUTCOME_TEXT_CHARACTERS,
    ) -> str:
        """Render retained evidence using the Job categories and source checks."""
        self._require_owner(acknowledged_attempt)
        redacted_diagnostic = self.failure_snapshot.redacted(self._redact)

        diagnostic_details = render(
            redacted_diagnostic,
            allowed=self.disclosure_settings.job_categories,
            origins=self._origins()
        )

        diagnostic_ref = self.failure_snapshot.occurrence
        identity_suffix = "\n" + f"{diagnostic_ref=}"
        diagnostic_text = self._redact(outcome_summary) + "\n" + diagnostic_details

        # v1 admits Unicode scalars without NUL. Preserve readable escapes
        # rather than letting malformed authored prose prevent terminalization.
        diagnostic_text = "".join(
            (
                ascii(text_character)[1:-1]
                if (text_character == "\x00") or (0xD800 <= ord(text_character) <= 0xDFFF)
                else text_character
            )
            for text_character in diagnostic_text
        )

        return _bounded_text(
            diagnostic_text=diagnostic_text,
            identity_suffix=identity_suffix,
            max_characters=min(maximum_characters, MAX_OUTCOME_TEXT_CHARACTERS),
        )

    def job_diagnostic(self, acknowledged_attempt: AcknowledgedAttempt) -> dict:
        """Project the same retained evidence into the bounded structured Job view."""
        self._require_owner(acknowledged_attempt)
        redacted_diagnostic = self.failure_snapshot.redacted(self._redact)

        diagnostic_document = project(
            redacted_diagnostic,
            allowed=self.disclosure_settings.job_categories,
            origins=self._origins(),
            maximum_bytes=MAX_FAILURE_DIAGNOSTIC_BYTES - 64,
        )

        diagnostic_document["schema_id"] = "nmr.failure_diagnostic.v1"

        require_failure_diagnostic(diagnostic_document)

        return diagnostic_document

    def unavailable_job_diagnostic(self, acknowledged_attempt: AcknowledgedAttempt) -> dict:
        """Keep outcome identity after the execution owner retains a projection failure."""
        self._require_owner(acknowledged_attempt)

        diagnostic_document = {
            "schema_id": "nmr.failure_diagnostic.v1",
            "root": 0,
            "nodes": [
                {
                    "occurrence": self.failure_snapshot.occurrence,
                    "error_type": None,
                    "origin": None,
                    "message": ["Structured diagnostic projection unavailable"],
                    "cause": None,
                    "context": None,
                    "children": [],
                    "omitted": True,
                }
            ],
        }

        require_failure_diagnostic(diagnostic_document)

        return diagnostic_document

    def operator_payload(
        self,
        acknowledged_attempt: AcknowledgedAttempt,
        *,
        outcome_summary: str,
        failure_code: str,
        maximum_bytes: int
    ) -> bytes:
        """Render retained evidence using the operator's configured categories."""
        self._require_owner(acknowledged_attempt)
        diagnostic_ref = self.failure_snapshot.occurrence
        job_ref = acknowledged_attempt.start.input.job_ref
        attempt_ref = acknowledged_attempt.admission.execution_attempt_ref
        report_header = self._redact(f"{diagnostic_ref=}; {job_ref=}; {attempt_ref=}; code={failure_code!r}\n")
        redacted_diagnostic = self.failure_snapshot.redacted(self._redact)
        diagnostic_details = render(redacted_diagnostic, allowed=self.disclosure_settings.operator_categories)

        operator_report_bytes = (
            report_header + self._redact(outcome_summary) + "\n" + diagnostic_details + "\n"
        ).encode("utf-8", errors="backslashreplace")

        if len(operator_report_bytes) <= maximum_bytes:
            return operator_report_bytes

        omission_suffix = (
            b"\n"
            b"[diagnostic details omitted]\n"
        )

        report_byte_budget = maximum_bytes - len(omission_suffix)

        if not (report_byte_budget >= len(report_header.encode("utf-8"))):
            raise ValueError(f"{report_byte_budget=} should hold the diagnostic identity; {len(report_header.encode('utf-8'))=}")

        return (
            operator_report_bytes[:report_byte_budget].decode("utf-8", errors="ignore").encode("utf-8")
            + omission_suffix
        )

    def emit_operator(
        self,
        acknowledged_attempt: AcknowledgedAttempt,
        *,
        outcome_summary: str,
        failure_code: str
    ) -> None:
        """Use the existing bounded stderr owner independently of log verbosity."""
        from provider_core.diagnostics import write_notice

        operator_notice_fd = sys.stderr.fileno()

        maximum_bytes = (
            os.fpathconf(operator_notice_fd, "PC_PIPE_BUF")
            if stat.S_ISFIFO(os.fstat(operator_notice_fd).st_mode)
            else MAX_EVIDENCE_BYTES
        )

        write_notice(
            self.operator_payload(
                acknowledged_attempt,
                outcome_summary=outcome_summary,
                failure_code=failure_code,
                maximum_bytes=maximum_bytes,
            )
        )
