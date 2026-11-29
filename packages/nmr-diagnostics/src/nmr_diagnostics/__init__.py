"""Producer diagnostics without provider runtime or scientific dependencies.

``render`` is a classification-only projection for standalone callers. It does
not authorize Job/source access. Provider sinks must establish that authority
before using it; mixed-source graphs need per-source authorization there.
"""

from .core import (
    DiagnosticError,
    DiagnosticSnapshot,
    Sensitive,
    Sensitivity,
    render,
    sensitivity,
    snapshot,
)

from .codec import DiagnosticCodec
from .projection import project

__all__ = (
    "DiagnosticError",
    "DiagnosticCodec",
    "DiagnosticSnapshot",
    "Sensitive",
    "Sensitivity",
    "render",
    "project",
    "sensitivity",
    "snapshot",
)
