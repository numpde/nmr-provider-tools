"""Accepted by typing; these require a narrow schema check or runtime admission.

This file records limits of the type proof, not approved production examples.
"""
from contract import MessageTemplate, SourceReference
from schemas import ArrayLengths

def exact_scalar_check(source: SourceReference) -> None:
    ArrayLengths(source, True, 127)  # bool is a Python subtype of int

UNKNOWN_SLOT = MessageTemplate(ArrayLengths, "Cannot read {absent_field}")  # AST_EXPECT
ATTRIBUTE_SLOT = MessageTemplate(ArrayLengths, "Cannot read {source.secret}")  # AST_EXPECT
CONVERSION_SLOT = MessageTemplate(ArrayLengths, "Cannot read {source!r}")  # AST_EXPECT
FORMAT_SLOT = MessageTemplate(ArrayLengths, "Count {coordinate_count:08d}")  # AST_EXPECT
