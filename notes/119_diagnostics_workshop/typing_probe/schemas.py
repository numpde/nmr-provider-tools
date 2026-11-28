"""Illustrative fact family, not production message implementation."""
from dataclasses import dataclass
from typing import Annotated
from contract import Category, DiagnosticFacts, MessageTemplate, SourceReference

@dataclass(frozen=True, slots=True, repr=False)
class ArrayLengths(DiagnosticFacts):
    source: Annotated[SourceReference, Category.JOB_CONTENT]
    coordinate_count: Annotated[int, Category.JOB_CONTENT]
    intensity_count: Annotated[int, Category.JOB_CONTENT]

ARRAY_LENGTH_MISMATCH = MessageTemplate(
    ArrayLengths,
    "Cannot read {source}: {coordinate_count} coordinates but {intensity_count} intensities.",
)
