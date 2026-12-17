"""Share conversation rejection types without importing transcript operations."""

from provider_core.container_guard import require_container

require_container()

from string.templatelib import Template
from typing import LiteralString
from dataclasses import replace

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitivity, sensitivity, render, snapshot


class ToolRejected(ValueError):
    """A correction retaining one immutable cause, never native worker frames.

    Tool owners supply their original error or a literal/template reason. The
    conversation projects it for the current model; exception stringification
    remains masked. Rejection is control flow, not a new scientific diagnosis.
    """

    def __init__(self, error: BaseException | DiagnosticSnapshot | Template | LiteralString, *, diagnostic_secrets=()):
        from provider_core.diagnostic_reporting import capture_diagnostic
        from provider_core.process_wire import decoded_error_evidence

        self.diagnostic_secrets = tuple(diagnostic_secrets)

        if isinstance(error, (BaseException, DiagnosticSnapshot)):
            captured = capture_diagnostic(error, diagnostic_secrets=self.diagnostic_secrets)
        else:
            with sensitivity(Sensitivity.INPUT):
                captured = DiagnosticSnapshot.from_message(error)

        self.error = captured

        # A transported snapshot does not carry permission to disclose INPUT.
        # Local tool errors/templates belong to this conversation's operation;
        # worker snapshots need the acquisition owner's explicit source bind.
        remote = decoded_error_evidence(error) if isinstance(error, BaseException) else None

        if type(error) is ToolRejected:
            self._input_origins = error.input_origins
        else:
            self._input_origins = (
                frozenset()
                if isinstance(error, DiagnosticSnapshot) or (remote is not None) or (captured.origin is None)
                else frozenset({captured.origin})
            )

        # Retain only identity, not the native exception or its frame graph.
        # ``raise ToolRejected(error) from error`` must not capture it twice.
        self._supplied_error_id = id(error) if isinstance(error, BaseException) else None

        super().__init__(render(captured))

    @property
    def input_origins(self) -> frozenset[str]:
        return self._input_origins

    @classmethod
    def _from_admitted_source(cls, diagnostic: DiagnosticSnapshot, *, diagnostic_secrets=()):
        rejection = cls(diagnostic, diagnostic_secrets=diagnostic_secrets)

        if rejection.error.origin is not None:
            rejection._input_origins = frozenset({rejection.error.origin})

        return rejection

    def retained_diagnostic(self) -> DiagnosticSnapshot:
        """Freeze native chaining attached by ``raise ... from ...`` at catch."""
        from provider_core.diagnostic_reporting import _snapshot_native_failure, capture_diagnostic
        from provider_core.diagnostics import operator_redactor

        if (
            (self.error.cause is None) and
            (self.__cause__ is not None) and
            (id(self.__cause__) != self._supplied_error_id)
        ):
            cause = capture_diagnostic(
                _snapshot_native_failure(self.__cause__, redact=operator_redactor(secrets=self.diagnostic_secrets)),
                diagnostic_secrets=self.diagnostic_secrets,
            )

            self.error = replace(self.error, cause=cause)

        return self.error


class ConversationFailed(RuntimeError):
    """Safe context with original private failures, separate from public routes."""

    # silent-defaults: allow-contract -- Local conversation refusals can precede any endpoint failure; an empty history records that fact without inventing an endpoint.
    def __init__(self, message, *, cause=None, endpoint_failures=(), correction_failures=()):
        super().__init__(message)
        self.cause = cause
        self.endpoint_failures = tuple(endpoint_failures)
        self.correction_failures = tuple(correction_failures)
