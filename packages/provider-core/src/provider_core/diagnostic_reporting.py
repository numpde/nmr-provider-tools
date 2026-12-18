"""Bind one captured occurrence to its actual Attempt before output projection.

The execution owner supplies its verified acknowledgement, not caller-authored
Job strings. This is an internal provider authority boundary, not an ACL service.
Each admitted source is projected separately; a wrapper never borrows another
read's origin. Deployment settings choose the categories admitted to each sink.
"""

from provider_core.container_guard import require_container

require_container()

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import os
import re
import stat
import sys
import logging
from pathlib import Path
import tomllib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provider_core.conversation_errors import ToolRejected

from nmr_diagnostics import (
    DiagnosticCodec,
    DiagnosticSnapshot,
    Sensitive,
    Sensitivity,
    project,
    render,
    sensitivity,
    snapshot,
)

from provider_core.attempt_record import AcknowledgedAttempt, MAX_EVIDENCE_BYTES, ProtectedEvidence
from provider_core.policy_defaults import policy_default
from provider_core.diagnostic_text import require_logging_namespaces
from provider_core.startup_file import read_startup_file
from provider_core.type_requirements import require_instance, require_type
from provider_core.validation.upstream.nmr.v1.attempt_request import MAX_OUTCOME_TEXT_CHARACTERS

from provider_core.validation.upstream.nmr.v1.failure_diagnostic import (
    MAX_FAILURE_DIAGNOSTIC_BYTES,
    canonical_diagnostic,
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

    operator_categories: frozenset[Sensitivity] = frozenset(
        Sensitivity[category.upper()]
        for category in policy_default("diagnostics", "operator")
    )

    job_categories: frozenset[Sensitivity] = frozenset(
        Sensitivity[category.upper()]
        for category in policy_default("diagnostics", "job")
    )

    model_categories: frozenset[Sensitivity] = frozenset(
        Sensitivity[category.upper()]
        for category in policy_default("diagnostics", "model")
    )

    @classmethod
    def from_config(cls, diagnostics_config):
        """Read the destination lists, rejecting unknown names and secrets.

        An empty list hides classified values for that destination; code-owned
        literal explanations and diagnostic references can still appear.
        """
        require_type(diagnostics_config, dict)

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
    """Settings shared by one operation and any work it starts.

    Load fresh settings for each new operation, then use that fixed copy until
    the operation finishes. These settings contain no credentials.
    """

    logging_level_name: str = policy_default("logging", "level")
    diagnostic_categories: DiagnosticSettings = DiagnosticSettings()
    logging_namespaces: tuple[tuple[str, str], ...] = ()

    @classmethod
    def emergency(cls):
        """Report an unavailable settings source without assuming its policy.

        Use only when the operation has no successfully captured settings.
        The report must identify this emergency policy and propagate the
        original settings failure. Public diagnostic text and failure identity
        remain visible; operator, input and external details do not. Supplied
        credentials still pass through the normal redaction owner.
        """

        return cls(
            # configuration-invariant: Emergency disclosure cannot depend on the failed settings source.
            logging_level_name="ERROR",
            diagnostic_categories=DiagnosticSettings(
                operator_categories=frozenset({Sensitivity.PUBLIC}),
                job_categories=frozenset(),
                model_categories=frozenset(),
            ),
        )

    @classmethod
    def load(cls, source: Path | None = None):
        """Read current settings for the next operation.

        Reread the deployment file on every call. Omitting the path uses the
        SDK defaults. Keep reading stored settings here so a database can replace
        the file without changing the code that uses those settings.
        Workers receive already-loaded settings through from_config; they do
        not reopen the provider's file.
        """

        if source is None:
            return cls()

        configuration = tomllib.loads(read_startup_file(source, maximum_bytes=65536).decode("utf-8"))

        return cls.from_config(configuration)

    @classmethod
    def from_config(cls, reporting_config):
        """Build settings from supplied [logging] and [diagnostics] values."""
        logging_config = reporting_config["logging"]

        require_type(logging_config, dict)

        if ("level" not in logging_config) or (set(logging_config) - {"level", "namespaces"}):
            raise ValueError(
                f"Cannot load logging settings with {tuple(logging_config)=}; "
                f"level is required and namespaces is the only optional field."
            )

        logging_level_name = logging_config["level"]

        require_type(logging_level_name, str)

        if not (logging_level_name in (allowed_logging_levels := logging.getLevelNamesMapping())):
            raise ValueError(f"{logging_level_name=} should be one of {tuple(allowed_logging_levels)=}")

        logging_namespaces = logging_config.get("namespaces", {})

        require_type(logging_namespaces, dict)

        return cls(
            logging_level_name,
            DiagnosticSettings.from_config(reporting_config["diagnostics"]),
            require_logging_namespaces(logging_namespaces),
        )

    def as_config(self):
        """Serialize settings for a child without transferring credentials."""

        return {
            "logging": {
                "level": self.logging_level_name,
                **({"namespaces": dict(self.logging_namespaces)} if self.logging_namespaces else {}),
            },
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
    *,
    capture: Callable[[BaseException], DiagnosticSnapshot] | None = None,
    reporting: ReportingSettings | None = None,
    diagnostic_secrets=(),
) -> tuple[DiagnosticSnapshot, ProtectedEvidence]:
    """Capture failure evidence, removing credentials before retaining bytes.

    Keep external text if any configured destination needs it. Each output
    later applies its own category list, so retaining a value does not publish
    it to every reader. Already discarded text cannot be recovered here.
    Capture failure supplements an already-declared scientific outcome with an
    explicit unavailable diagnostic. It does not choose another outcome code.
    """

    if reporting is None:
        reporting = ReportingSettings.load()

    retained_categories = (
        reporting.diagnostic_categories.operator_categories
        | reporting.diagnostic_categories.job_categories
        | reporting.diagnostic_categories.model_categories
    )

    return _capture_diagnostic(
        reported_failure,
        capture=capture,
        diagnostic_secrets=diagnostic_secrets,
        retained_categories=retained_categories
    )


def capture_diagnostic(reported_failure, *, diagnostic_secrets=()) -> DiagnosticSnapshot:
    """Keep a tool error until its conversation decides which details to retain.

    Remove credentials here, but leave category selection to the conversation.
    Loading separate settings for the error could discard details that the
    conversation's settings allow.
    """

    return _capture_diagnostic(reported_failure, diagnostic_secrets=diagnostic_secrets, retained_categories=None)[0]


def _snapshot_native_failure(failure: BaseException, *, redact) -> DiagnosticSnapshot:
    """Walk native links once; related owners lend already-frozen diagnostics."""
    from provider_core.failure_projection import current_model_report, owned_relationships

    captured = snapshot(
        failure,
        related=lambda related_failure: (
            related_cause
            for (_, related_cause) in owned_relationships(related_failure)
            if related_cause is not None
        ),
        details=_owned_native_details,
    )

    # An interpreter can lend its final quote, never its source graph.
    # Give that one field an independent origin, preserving the original
    # occurrence and all native links for operator and structured views.
    report = current_model_report(failure)
    if report is not None:
        # Admission drops oversized scalars entirely. Scrub the whole
        # explanation before a display cut can split a credential.
        display = _bounded_text(
            diagnostic_text=redact(report.model_summary),
            identity_suffix="",
            max_characters=MAX_OUTCOME_TEXT_CHARACTERS,
        )
        with sensitivity(Sensitivity.INPUT, independent=True):
            claim = report.classify(display)
            explanation = DiagnosticSnapshot.from_message(
                t"Interpreter reported: {claim} " + _owned_native_details(failure)
            )

        return replace(
            explanation,
            occurrence=captured.occurrence,
            error_type=captured.error_type,
            cause=captured.cause,
            context=captured.context,
            children=captured.children,
            locations=captured.locations,
            notes=captured.notes,
            omitted=captured.omitted,
        )

    return captured


def _capture_diagnostic(reported_failure, *, diagnostic_secrets, retained_categories, capture=None):
    from provider_core.diagnostics import operator_redactor

    credential_redactor = operator_redactor(secrets=diagnostic_secrets)

    if capture is not None:
        require_instance(reported_failure, BaseException)
    elif not isinstance(reported_failure, BaseException):
        require_type(reported_failure, DiagnosticSnapshot)

    captured_diagnostic = None

    try:
        from provider_core.conversation_errors import ToolRejected
        from provider_core.payload import PayloadRejected

        if capture is not None:
            captured_diagnostic = capture(reported_failure)

            require_type(captured_diagnostic, DiagnosticSnapshot)
        elif type(reported_failure) is DiagnosticSnapshot:
            captured_diagnostic = reported_failure
        elif type(reported_failure) is PayloadRejected:
            # Its codec-owned message/ref survives even if native cause capture fails.
            captured_diagnostic = reported_failure._diagnostic

            captured_diagnostic = reported_failure.retained_diagnostic()
        elif type(reported_failure) is ToolRejected:
            captured_diagnostic = reported_failure.error
            captured_diagnostic = reported_failure.retained_diagnostic()
        elif isinstance(reported_failure, BaseException):
            from provider_core.process_wire import decoded_error_evidence

            remote_evidence = decoded_error_evidence(reported_failure)

            if (remote_evidence is not None) and (remote_evidence.diagnostic is not None):
                captured_diagnostic = remote_evidence.diagnostic
            else:
                captured_diagnostic = _snapshot_native_failure(reported_failure, redact=credential_redactor)

        # A tool error can arrive before its conversation supplies the settings.
        # Keep its external text until the conversation decides whether to retain it.
        captured_diagnostic = captured_diagnostic.redacted(
            credential_redactor,
            drop_external_text=(
                (retained_categories is not None) and (Sensitivity.EXTERNAL not in retained_categories)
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


def _job_details(
    diagnostic: DiagnosticSnapshot,
    allowed: frozenset[Sensitivity],
    origins: frozenset[str],
    *,
    explained: bool,
) -> str:
    """Present the interpreter's current explanation, never a transcript of past visits."""

    # Summary selection stops at the first interpreter on the explicit cause
    # chain. Never suppress an independent input, context or sibling report.
    covered = diagnostic if explained else None

    while (covered is not None) and (covered.error_type != "InterpretationFailed"):
        covered = covered.cause

    if covered is diagnostic:
        return ""

    def visible(node):
        if (node is None) or (node is covered):
            return None

        if node.error_type == "ModelReportedInterpretationProblem":
            # Individual reports and their native causes are history. The
            # interpreter owns the source-labelled explanation of exhaustion.
            return None

        return replace(
            node,
            locations=node.locations if Sensitivity.OPERATOR in allowed else (),
            cause=visible(node.cause),
            context=visible(node.context),
            children=() if node.error_type == "InterpretationFailed" else tuple(
                view for child in node.children if (view := visible(child)) is not None
            ),
        )

    if diagnostic.error_type in ("InterpretationFailed", "ModelReportedInterpretationProblem"):
        current = replace(diagnostic, cause=None, context=None, children=(), locations=(), notes=())
        return render(current, allowed=allowed, origins=origins)

    # The generic exception class adds no context to provider-authored prose.
    # Keep specific error types and the full structured graph intact.
    if diagnostic.error_type == "DiagnosticError":
        diagnostic = replace(diagnostic, error_type=None)

    return render(visible(diagnostic), allowed=allowed, origins=origins)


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


def _join_diagnostic_views(views: list[dict]) -> dict:
    """Join already-admitted trees without merging their source permissions."""
    nodes = []
    source_roots = []

    for view in views:
        offset = len(nodes)

        if offset:
            source_roots.append(offset)

        for original in view["nodes"]:
            node = dict(original)

            for relation in ("cause", "context"):
                if node[relation] is not None:
                    node[relation] += offset

            node["children"] = [(child + offset) for child in node["children"]]

            nodes.append(node)

    nodes[0]["children"].extend(source_roots)

    return {"schema_id": "nmr.failure_diagnostic.v1", "root": 0, "nodes": nodes}


def _remove_diagnostic_tail(view: dict) -> None:
    """Remove a tree's last leaf and mark its parent's lost relationship."""
    removed = len(view["nodes"]) - 1

    view["nodes"].pop()

    for node in view["nodes"]:
        for relation in ("cause", "context"):
            if node[relation] == removed:
                node[relation] = None
                node["omitted"] = True

        if removed in node["children"]:
            node["children"].remove(removed)
            node["omitted"] = True


def _bound_diagnostic_views(views: list[dict]) -> dict:
    """Prefer admitted source facts over wrapper detail within the v1 budget."""
    document = _join_diagnostic_views(views)

    while (len(document["nodes"]) > 16) or (len(canonical_diagnostic(document)) > MAX_FAILURE_DIAGNOSTIC_BYTES):
        # Preserve the primary identity and source roots before technical tails.
        reduction_order = [views[0], *reversed(views[1:])]

        reducible = next((view for view in reduction_order if len(view["nodes"]) > 1), None)

        if reducible is not None:
            _remove_diagnostic_tail(reducible)
        else:
            reducible = next((view for view in reduction_order if view["nodes"][0]["message"]), None)

            if reducible is not None:
                reducible["nodes"][0]["message"].pop()
                reducible["nodes"][0]["omitted"] = True
            elif len(views) > 1:
                views.pop()
                views[0]["nodes"][0]["omitted"] = True
            else:
                raise ValueError("Cannot fit the diagnostic identity within the Job diagnostic budget")

        document = _join_diagnostic_views(views)

    return document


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
    input_diagnostics: tuple[AttemptDiagnostic, ...] = field(repr=False)

    def __init__(
        self,
        acknowledged_attempt: AcknowledgedAttempt,
        failure_snapshot: DiagnosticSnapshot,
        *,
        diagnostic_secrets: tuple[str, ...] = (),
        reporting: ReportingSettings | None = None,
        input_diagnostics: tuple[AttemptDiagnostic, ...] = (),
    ) -> None:
        """Use the Attempt's settings for every output of this error report.

        Supply settings already loaded for the operation. If none are supplied,
        read them once when constructing this report and keep that copy.
        """
        require_type(acknowledged_attempt, AcknowledgedAttempt)
        require_type(failure_snapshot, DiagnosticSnapshot)
        object.__setattr__(self, "acknowledged_attempt", acknowledged_attempt)
        object.__setattr__(self, "failure_snapshot", failure_snapshot)
        object.__setattr__(self, "diagnostic_secrets", diagnostic_secrets)

        if reporting is None:
            reporting = ReportingSettings.load()

        object.__setattr__(self, "disclosure_settings", reporting.diagnostic_categories)
        require_type(input_diagnostics, tuple)

        for source in input_diagnostics:
            require_type(source, AttemptDiagnostic)
            source._require_owner(acknowledged_attempt)

            if source.input_diagnostics:
                raise ValueError("Input diagnostic branches must be flat source views")

            if source.disclosure_settings != self.disclosure_settings:
                raise ValueError("Input diagnostics must use this Attempt's disclosure categories")

        object.__setattr__(self, "input_diagnostics", input_diagnostics)

    def _redact(self, diagnostic_text: str) -> str:
        from provider_core.diagnostics import operator_redactor

        source_secrets = tuple(secret for source in self.input_diagnostics for secret in source.diagnostic_secrets)

        return operator_redactor(secrets=self.diagnostic_secrets + source_secrets)(diagnostic_text)

    def tool_rejection(self, acknowledged_attempt: AcknowledgedAttempt) -> ToolRejected:
        """Return correction feedback after the source owner admits Job membership.

        Construct this source view only at the owner that verified the selected
        input belongs to this Job; an acknowledgement alone cannot prove that.
        """
        from provider_core.conversation_errors import ToolRejected

        self._require_owner(acknowledged_attempt)

        if self.input_diagnostics:
            raise ValueError("Tool correction requires one admitted source diagnostic")

        return ToolRejected._from_admitted_source(self.failure_snapshot, diagnostic_secrets=self.diagnostic_secrets)

    def _require_owner(self, acknowledged_attempt: AcknowledgedAttempt) -> None:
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
        primary_failure_explained: bool = False,
        maximum_characters: int = MAX_OUTCOME_TEXT_CHARACTERS,
    ) -> str:
        """Render retained evidence using the Job categories and source checks.

        Pass the summary and primary_failure_explained from the same AnalysisFailure.
        A standalone summary makes no claim to cover a retained cause.
        """
        self._require_owner(acknowledged_attempt)
        diagnostic_ref = self.failure_snapshot.occurrence
        identity_suffix = "\n" + f"{diagnostic_ref=}"
        maximum_characters = min(maximum_characters, MAX_OUTCOME_TEXT_CHARACTERS)
        summary = self._redact(outcome_summary)

        details = []

        for source in (*self.input_diagnostics, self):
            detail = _job_details(
                source.failure_snapshot.redacted(self._redact),
                self.disclosure_settings.job_categories,
                source._origins(),
                explained=(source is self) and primary_failure_explained,
            )

            if detail:
                details.append(detail)

            if sum(map(len, details)) >= maximum_characters:
                break

        diagnostic_details = "\n".join(details)

        # Keep the provider's explanation first. A long summary must leave
        # room for the actual input measurement or other admitted cause.
        available = maximum_characters - len(identity_suffix) - 1
        if (len(summary) + len(diagnostic_details)) > available:
            summary_budget = max(available // 2, available - len(diagnostic_details))
            if len(summary) > summary_budget:
                summary = summary[:summary_budget - 1] + "…"

        diagnostic_text = summary + "\n" + diagnostic_details if details else summary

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
            max_characters=maximum_characters,
        )

    def job_diagnostic(self, acknowledged_attempt: AcknowledgedAttempt) -> dict:
        """Project the same retained evidence into the bounded structured Job view."""
        self._require_owner(acknowledged_attempt)
        redacted_diagnostic = self.failure_snapshot.redacted(self._redact)

        # The v1 structured view carries public and admitted source facts.
        # Job text separately applies the full configured destination policy.
        structured_categories = self.disclosure_settings.job_categories & {
            Sensitivity.PUBLIC,
            Sensitivity.INPUT,
        }

        diagnostic_document = project(
            redacted_diagnostic,
            allowed=structured_categories,
            origins=self._origins(),
            maximum_bytes=MAX_FAILURE_DIAGNOSTIC_BYTES - 64,
        )

        diagnostic_document["schema_id"] = "nmr.failure_diagnostic.v1"

        if self.input_diagnostics:
            diagnostic_views = [diagnostic_document]

            for input_diagnostic in self.input_diagnostics[:15]:
                diagnostic_views.append(
                    project(
                        input_diagnostic.failure_snapshot.redacted(self._redact),
                        allowed=structured_categories,
                        origins=input_diagnostic._origins(),
                        maximum_bytes=MAX_FAILURE_DIAGNOSTIC_BYTES - 64,
                    )
                )

            if len(self.input_diagnostics) > 15:
                diagnostic_document["nodes"][0]["omitted"] = True

            diagnostic_document = _bound_diagnostic_views(diagnostic_views)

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

        if self.input_diagnostics:
            source_details = []

            for source in self.input_diagnostics:
                source_details.append(
                    render(
                        source.failure_snapshot.redacted(self._redact),
                        allowed=self.disclosure_settings.operator_categories,
                    )
                )

                if (
                    sum(
                        len(detail.encode("utf-8", errors="backslashreplace"))
                        for detail in source_details
                    )
                    >= maximum_bytes
                ):
                    break

            diagnostic_details = "\n".join((*source_details, diagnostic_details))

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
