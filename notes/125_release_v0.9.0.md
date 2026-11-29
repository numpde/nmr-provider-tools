# Provider core 0.9.0

Terminal failures now include a bounded structured Job-safe diagnostic alongside
the existing code and short message. Typed facts, original occurrences and cause
links survive API persistence and authorized Job-history readback. Operator
paths, credentials, foreign-source input and unreviewed external text stay out
of this projection. Reductions and unavailable projections remain explicit.

The shared execution owner binds facts to the acknowledged Attempt and retains
the exact publication bytes. Acknowledgements must echo the same diagnostic,
including scalar types; retries do not regenerate evidence or repeat science.
The producer's outcome code remains authoritative.

Requires Python 3.14 and nmr-diagnostics 0.1.1. Deploy the paired API contract
supporting `nmr.failure_diagnostic.v1` before updating a running provider. Older
failures without structured evidence remain readable. The SDK does not retry a
rejected new request after stripping its diagnostic.

Model feedback also rejects an issue attributed to an Upload outside the
observation's declared sources, even when it is another current Job member.
Interpreter failure reports retain their original model visit and correction
turn facts in the operator view without inventing causal edge roles.

This release does not add a UI, private operator-log storage, scientific changes
or deployment. Multi-source groups do not acquire disclosure permission merely
from their wrapper; current terminal input admission remains root-source scoped.
