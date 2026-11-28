from dataclasses import dataclass
from contract import Category, DiagnosticContent, DiagnosticRecord, Reporter, SourceReference, message, source_fact
from schemas import ARRAY_LENGTH_MISMATCH, ArrayLengths
from typing import assert_never

def report_lengths(reporter: Reporter, source: SourceReference) -> None:
    facts = ArrayLengths(source=source, coordinate_count=128, intensity_count=127)
    reporter.record(DiagnosticRecord(content=ARRAY_LENGTH_MISMATCH.bind(facts)))

def report_zip_selection(reporter: Reporter, source: SourceReference) -> None:
    content = message(
        "Cannot select zip_member_name={zip_member_name} because matching_member_count={matching_member_count}.",
        zip_member_name=source_fact("spectrum.csv", source=source),
        matching_member_count=source_fact(2, source=source),
    )
    reporter.record(DiagnosticRecord(content=content))

class InputReadError(Exception):
    def __init__(self, content: DiagnosticContent) -> None:
        super().__init__()
        self.content = content

@dataclass(frozen=True, repr=False)
class InspectionIssue:
    content: DiagnosticContent

def mixed_scientific_issues() -> tuple[InspectionIssue, ...]:
    source = SourceReference(upload_ref="fixture-upload", member="spectrum.csv")
    zip_content = message(
        "Cannot select {member}: found {count} matches.",
        member=source_fact(source), count=source_fact(2, source=source),
    )
    lengths_content = ARRAY_LENGTH_MISMATCH.bind(
        ArrayLengths(source=source, coordinate_count=128, intensity_count=127)
    )
    try:
        raise InputReadError(lengths_content)
    except InputReadError as error:
        return (InspectionIssue(zip_content), InspectionIssue(error.content))

def category_policy(category: Category) -> bool:
    match category:
        case Category.CODE_FACT | Category.JOB_CONTENT:
            return True
        case Category.OPERATOR_DETAIL | Category.UNREVIEWED_EXTERNAL | Category.CREDENTIAL:
            return False
        case _:
            assert_never(category)
