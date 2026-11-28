"""Classify rejected values without importing transport or runtime owners."""

from string.templatelib import Template
from typing import LiteralString, Self
from dataclasses import replace

from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, render, sensitivity, snapshot


class ValueRejected(DiagnosticError, ValueError):
    """An admission refusal with explicitly classified contract facts.

    A caller's scientific scope cannot authorize an invalid wire/configuration
    value. Owners label only their approved facts explicitly.
    """

    def __init__(self, message: Template | LiteralString):
        with sensitivity(Sensitivity.EXTERNAL):
            super().__init__(message)
        # Ordinary validation errors must still name the approved contract.
        # Derive their public text from the same content, before Python adds
        # native chaining. This grants no INPUT or OPERATOR disclosure.
        public = replace(snapshot(self), error_type=None)
        self.args = (render(public, allowed=frozenset({Sensitivity.PUBLIC})),)

    @classmethod
    def from_type_error(cls, diagnostic: str) -> Self:
        """Adapt the canonical type checker's expression/type-only callback."""
        type_mismatch = Sensitive(diagnostic, Sensitivity.OPERATOR)
        return cls(t"{type_mismatch=}")
