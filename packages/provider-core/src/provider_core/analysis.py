"""Binding-owned scientific outcomes and the asynchronous per-Attempt session.

The split follows NMRPeak 1697dc84dd1d76ae25b04efc8183fd80614000e5,
nmrpeak_provider/attempt_lifecycle.py::prepare_execution/execute_prepared and
runner_session.py::generate. Its channel retirement does not prove process exit;
each consumer must qualify its actual worker/controller retirement contract.
"""

from provider_core.container_guard import require_container

require_container()

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import auto
from typing import Protocol
from typing import LiteralString

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, sensitivity
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings, admit_diagnostic

from provider_core.attempt_record import AcknowledgedAttempt, ProtectedEvidence
from provider_core.contribution_errors import ErrorCode
from provider_core.payload import EncodedPayload
from provider_core.validation.upstream.nmr.v1.attempt_request import require_failure_code
from provider_core.validation.upstream.nmr.v1.job_input import VerifiedJobInput
from provider_core.runner_session import RunnerSession
from provider_core.type_requirements import require_instance, require_type


class ReportCondition(Protocol):
    """One phase's awaited condition reporting and current local permission.

    Call require_execution immediately before committing a binding effect, after
    any intervening await. It samples the actual phase/controller authority; it
    does not fetch server state, reserve future permission or retract submitted
    work. Owned child tasks on the same loop may use this same phase capability.
    """

    async def __call__(self, condition_code: str | None) -> None: ...

    def require_execution(self) -> None: ...


class AnalysisOutcomeUnresolved(RuntimeError):
    """No publishable outcome was established; retain this Attempt's live owner.

    Chain the original exception when one exists. This marker authorizes neither
    FAIL, scientific replay nor claim release. Provider resource readiness and
    the decision to continue unrelated work remain with the binding.
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisSuccess:
    """Publish one codec-produced payload, retaining its exact encoded bytes."""

    result: EncodedPayload = field(repr=False)
    evidence: ProtectedEvidence = field(repr=False)

    def __post_init__(self):
        require_type(self.result, EncodedPayload)
        require_type(self.evidence, ProtectedEvidence)


@dataclass(frozen=True, slots=True, kw_only=True, init=False)
class AnalysisFailure:
    """A public failure whose producer declares its code through ErrorCode.

    Providers own their vocabularies. Only terminal serialization converts the
    selected member to its wire string; arbitrary runtime exceptions stay separate.
    Pass settings already chosen for the operation. Otherwise, load them once
    here. Use the same settings when capturing and publishing this failure.
    Independent protected evidence is retained exactly when supplied. It does
    not replace the typed diagnostic or grant permission to publish those bytes.
    Input owners may retain flat source views after checking current-Job
    membership. Execution binds those same views to its acknowledged Attempt.
    Supply a capture function when the provider needs a custom snapshot.
    Core selects service advice on the same native failure before capture.
    The optional service context states what did not run when that advice
    replaces the provider's fallback message.
    """

    code: ErrorCode
    message: str = field(repr=False)
    primary_failure_explained: bool = field(repr=False)
    error: DiagnosticSnapshot = field(repr=False)
    evidence: ProtectedEvidence = field(repr=False)

    reporting: ReportingSettings = field(repr=False)
    input_diagnostics: tuple[AttemptDiagnostic, ...] = field(repr=False)

    def __init__(
        self,
        *,
        code: ErrorCode,
        message: LiteralString,
        error: BaseException | DiagnosticSnapshot,
        capture: Callable[[BaseException], DiagnosticSnapshot] | None = None,
        service_context: LiteralString | None = None,
        reporting: ReportingSettings | None = None,
        diagnostic_secrets=(),
        evidence: ProtectedEvidence | None = None,
        input_diagnostics: tuple[AttemptDiagnostic, ...] = (),
    ) -> None:
        from provider_core.failure_projection import select_job_summary

        require_instance(code, ErrorCode)
        require_failure_code(code.value)
        require_type(message, str)

        if service_context is not None:
            require_type(service_context, str)

        if evidence is not None:
            require_type(evidence, ProtectedEvidence)

        if reporting is None:
            reporting = ReportingSettings.load()

        require_type(input_diagnostics, tuple)
        for source in input_diagnostics:
            require_type(source, AttemptDiagnostic)
            if source.input_diagnostics:
                raise ValueError("Input diagnostic branches must be flat source views")
            if source.disclosure_settings != reporting.diagnostic_categories:
                raise ValueError("Input diagnostics must use the operation's disclosure categories")

        source_secrets = tuple(secret for source in input_diagnostics for secret in source.diagnostic_secrets)
        (summary, primary_failure_explained) = select_job_summary(error, message, service_context=service_context)
        (captured, diagnostic_evidence) = admit_diagnostic(
            error,
            capture=capture,
            reporting=reporting,
            diagnostic_secrets=(*diagnostic_secrets, *source_secrets),
        )

        object.__setattr__(self, "code", code)
        object.__setattr__(self, "message", summary)
        object.__setattr__(self, "primary_failure_explained", primary_failure_explained)
        object.__setattr__(self, "error", captured)
        object.__setattr__(self, "evidence", diagnostic_evidence if evidence is None else evidence)
        object.__setattr__(self, "reporting", reporting)
        object.__setattr__(self, "input_diagnostics", input_diagnostics)


class ObservedWorkerCrash(DiagnosticError, RuntimeError):
    """Original native exit evidence supplied by the current scientific owner.

    Construction does not authorize FAIL. Core must still admit this exact
    Attempt, phase and owner before selecting a report. Cause and evidence are
    protected diagnostics; public wording uses only the phase and exit status.
    The operation supplies its reporting snapshot and secrets at construction;
    publication inherits them without loading another policy.
    """

    class Code(ErrorCode):
        WORKER_CRASHED = auto()

    def __init__(self, acknowledged, *, phase, owner, runner, evidence, cause, reporting: ReportingSettings, diagnostic_secrets):
        require_type(acknowledged, AcknowledgedAttempt)

        if not (phase in (expected_phases := ("preparing", "running"))):
            raise ValueError(f"{phase=} ∉ {expected_phases=}")

        if not (owner is not None):
            raise ValueError(f"{owner=} should identify the scientific owner")

        require_type(runner, RunnerSession)

        require_type(evidence, ProtectedEvidence)
        require_type(reporting, ReportingSettings)

        if cause is not None:
            require_instance(cause, BaseException)

        original_worker_exit = runner.original_exit

        if not (original_worker_exit is not None):
            raise ValueError(f"{original_worker_exit=} should record an exit observed before local interruption")

        (self.acknowledged, self.phase, self.owner) = (acknowledged, phase, owner)
        (self.runner, self.native_exit) = (runner, original_worker_exit)
        (self.evidence, self.cause) = (evidence, cause)
        self.reporting = reporting
        self.diagnostic_secrets = tuple(diagnostic_secrets)

        with sensitivity(Sensitivity.PUBLIC):
            worker_returncode = original_worker_exit.returncode
            worker_role = Sensitive(original_worker_exit.role, Sensitivity.OPERATOR)
            worker_generation = Sensitive(original_worker_exit.generation, Sensitivity.OPERATOR)
            worker_operation = Sensitive(original_worker_exit.operation, Sensitivity.OPERATOR)

            super().__init__(
                t"{worker_returncode=} during {phase=}; {worker_role=}; {worker_generation=}; {worker_operation=}"
            )

        self.__cause__ = cause

    @classmethod
    def from_session(cls, acknowledged, *, phase, owner, runner, evidence, cause, reporting: ReportingSettings, diagnostic_secrets):
        """Retain the operation's policy and secrets with its observed exit."""
        return cls(
            acknowledged, phase=phase, owner=owner, runner=runner, evidence=evidence, cause=cause,
            reporting=reporting, diagnostic_secrets=diagnostic_secrets,
        )

    def public_failure(self):
        """Capture the admitted crash using its original operation settings."""
        return AnalysisFailure(
            code=self.Code.WORKER_CRASHED,
            message="Worker exited unexpectedly without a verified scientific result.",
            error=self,
            reporting=self.reporting,
            diagnostic_secrets=self.diagnostic_secrets,
            evidence=self.evidence,
        )


@dataclass(frozen=True, slots=True, eq=False)
class PreparedAnalysis:
    """Session-owned handle whose input identity digest must precede dispatch.

    Identity describes the admitted candidate without source bytes or secrets.
    This instance grants no replay authority: the session accepts it by identity
    once, while its live worker allocation remains owned by that session.
    """

    identity: ProtectedEvidence = field(repr=False)

    def __post_init__(self):
        require_type(self.identity, ProtectedEvidence)


class AnalysisSession(Protocol):
    """One bounded async owner existing before preparation can acquire resources.

    Start the requested analysis only in execute(). Preparation may run input
    workers, but must never dispatch the calculation or activate a batch entry.
    Preparation binds the Attempt, current generation and exact admitted inputs to
    a live handle. Execute verifies that handle belongs to this session and consumes
    it before work. Core retains its candidate identity digest, never the live authority.
    Calls must yield while workers run and impose their own aggregate deadlines.
    Session I/O must not share the executor's single-exchange API transport:
    server observation continues concurrently while preparation or execution runs.

    Each phase receives its own awaited condition callable. Supply only reviewed
    public codes or None to clear a condition; never derive codes from exception,
    input or endpoint text. Grammar admission cannot establish public provenance.
    Core binds the Attempt and phase,
    serializes API effects and confirms the receipt before the await returns.
    Propagate reporting failure before dependent work; core also refuses the next
    phase or publication if a binding catches that failure. A retained callable
    expires when its phase finishes or core stops observing that phase. Bindings
    own and await any child work. Calls are sequential; detached or concurrent
    reporting is outside this contract.

    Check report_condition.require_execution() immediately before native work or
    scientific submission, including after awaited preparation or retirement.
    Scheduled child work must check at its actual effect boundary; a check before
    scheduling does not reserve permission across the later task handoff.

    Retire must observe that this exact Attempt's work stopped and required grants
    were released, including partially prepared or interrupted work. It returns
    None only after confirmation, otherwise raises. Warm worker reuse additionally
    requires the binding's qualified quiescence policy; core grants no such reuse.
    A stop request, closed channel or cancelled Python task is not confirmation.

    JobService can report unexpected preparation errors as preparation_failed after
    confirmed retirement and fresh permission. Raise AnalysisOutcomeUnresolved
    when no result or reviewed public failure can be established. Preserve its
    original cause and never return it as an outcome.
    Core retains ownership without fabricating FAIL; original retirement must be
    confirmed before continuation.
    """

    async def prepare(
        self,
        acknowledged: AcknowledgedAttempt,
        instructions: VerifiedJobInput,
        *,
        report_condition: ReportCondition
    ) -> PreparedAnalysis | AnalysisFailure: ...

    async def execute(
        self,
        prepared: PreparedAnalysis,
        *,
        report_condition: ReportCondition
    ) -> AnalysisSuccess | AnalysisFailure: ...

    async def retire(self) -> None: ...


async def retire_session(session):
    """Confirm the protocol result for both pre-start and execution cleanup."""
    retirement_return = await session.retire()

    require_type(retirement_return, type(None))
