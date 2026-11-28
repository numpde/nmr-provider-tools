"""Each marked line is intended to be rejected by strict static checking."""
from contract import Category, DiagnosticRecord, MessageTemplate, Reporter, SourceReference, message, source_fact
from schemas import ARRAY_LENGTH_MISMATCH, ArrayLengths
from typing import assert_never

def wrong_fact_type(source: SourceReference) -> None:
    ArrayLengths(source=source, coordinate_count="128", intensity_count=127)  # EXPECT: fact type

def missing_fact(source: SourceReference) -> None:
    ArrayLengths(source=source, coordinate_count=128)  # EXPECT: missing field

def dynamic_template(untrusted: str) -> None:
    MessageTemplate(ArrayLengths, untrusted)  # EXPECT: nonliteral template

def interpolated_template(untrusted: str) -> None:
    MessageTemplate(ArrayLengths, f"Cannot read {untrusted}")  # EXPECT: flattened input

def wrong_binding() -> None:
    ARRAY_LENGTH_MISMATCH.bind("flattened explanation")  # EXPECT: wrong fact record

def raw_record(reporter: Reporter) -> None:
    reporter.record("raw diagnostic")  # EXPECT: raw sink string
    reporter.record({"message": "raw diagnostic"})  # EXPECT: raw sink dict
    reporter.record(ValueError("raw exception"))  # EXPECT: raw sink error
    DiagnosticRecord(content="raw message")  # EXPECT: raw record text

def incomplete_policy(category: Category) -> bool:
    match category:
        case Category.CODE_FACT:
            return True
        case _:
            assert_never(category)  # EXPECT: missing category cases

def raw_named_fields(source: SourceReference, private_name: str) -> None:
    message("Cannot select {member}", member=private_name)  # EXPECT: raw string field
    message("Found {count} matches", count=2)  # EXPECT: raw numeric field
    message("Cannot inspect {cause}", cause=ValueError("private"))  # EXPECT: raw exception field
    source_fact(object(), source=source)  # EXPECT: arbitrary object wrapper
    source_fact("unattributed text")  # EXPECT: source scalar needs origin
