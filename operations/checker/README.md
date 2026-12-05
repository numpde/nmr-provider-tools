# Selected consumer source checks

Diagnostic checks use the normal checker lifecycle and explicit source-file
selection. The lane runs the diagnostic-message and debug-field
checks, plus the adoption-independent diagnostic-flow check, together by default.
Supply `TEST_PATTERN=test_<name>.py` for a focused
run; the core unit target supports the same selector:

```sh
make tests/repository/diagnostics DOCKER_CONTEXT=agentic \
    CHECK_SOURCE_ROOT=/home/ra/repos/nmr-input \
    CHECK_SOURCE_FILES='src/nmr_input/errors.py src/nmr_input/jcamp.py'
make tests/unit/diagnostics DOCKER_CONTEXT=agentic
```

These offline lanes use the same prepared, fingerprint-verified checker as
other repository tests, including its declared Python 3.14 base. They never
pull an image. Include domain exception definitions with selected
callers so the diagnostic check can follow their inheritance. The check follows
ordinary imports and aliases; it is not whole-program taint analysis. Deferred
message typing supplements the source check. No scientific dependencies are
needed to inspect consumer source.

`test_diagnostic_flow_posture.py` reports caught-exception text conversion,
exception interpolation, eager JSON/byte decoding in recognized logging calls,
message-field stringification and records carrying both `message` and
`diagnostic`. The last two require owner review; syntax does not establish a
leak or duplicate authority. Native chaining, `exc_info=error`, ordinary scalar
formatting and scientific JSON serialization outside logging are accepted.
Detection follows direct catch bindings, simple aliases, annotated exception
parameters and ordinary logging/JSON imports. It does not trace arbitrary
helpers, stored pre-rendered strings or runtime logger factories.
Selected mixed diagnostic carriers are recognized from their declared
Snapshot/exception/Template union. Visible preformatting is rejected in that
argument and in `DiagnosticSnapshot.from_message`; native error and snapshot
references remain valid. Indirect values still depend on the typed contract.
Direct t-strings passed to recognized standard-library logging calls are also
refused: the standard formatter does not perform classified Template projection
and may print the raw interpolation values. Use the shared diagnostic sink;
construction-time sensitivity alone does not modify standard logging. Simple
same-scope Template assignments/aliases and typed Template parameters are tracked.
Lack of adoption does not exempt SDK or provider source. The current SDK-wide
generic scan reports 33 findings, including 25 in SDK runtime modules; it remains
non-green pending owner review or migration. A finding does not itself prove
disclosure: a deliberate output boundary can legitimately encode an already
admitted document. The final common diagnostic package passes all 28 tests in
this lane. No baseline suppression is installed.

Run an existing detector against explicitly selected Python files:

```sh
make tests/repository/quality DOCKER_CONTEXT=science PRIVACY_TESTS=0 \
    TEST_PATTERN=test_negated_call_parentheses_posture.py \
    CHECK_SOURCE_ROOT=/home/ra/repos/nmrpeak-repro \
    CHECK_SOURCE_FILES='nmrpeak_provider/analysis_session.py nmrpeak_provider/provider_main.py nmrpeak_provider/scientific_execution.py nmrpeak_provider/nmrpeak_binding.py'
```

Use `tests/repository/quality/report` with the same arguments and redirect stdout
to an HTML file for the existing report. Failures retain a nonzero exit status.
The report records the consumer root and selected filenames alongside the SDK
checker revision. Selecting consumer source does not change its SDK runtime pin.

If the SDK checkout's admitted checker is missing, use its maintained preparation
sequence in `make help` (`checks/prepare` acquires dependencies; offline
`checks/image/build` uses an already prepared bootstrap and wheelhouse).
`checks/dependencies/check` only verifies the cache; it does not prepare an image.
Selector edits use mounted checker code and do not require a new image.

Both source arguments must be Make command-line assignments on one quality target,
with one explicit `TEST_PATTERN`. The root must be an absolute local directory.
Files are space-separated relative `.py` paths; filenames containing whitespace
or commas, traversal, symlink components, missing files and private directories
(`.git`, `.agents`, `.aws`, `.codex`, `secrets`, `release-artifacts`) are refused.
Bootstrap copies, dependency directories and generated caches are also excluded.
Add related unit test paths explicitly; they are inspected, not executed.

Only the named consumer files are mounted, individually and read-only. Other
consumer files and credentials are not mounted. The SDK's public checker source
and fixtures remain available, with no container network or writable host mount.
As with the normal source-check lane, this runs trusted SDK detectors, not arbitrary
consumer code in an adversarial sandbox.

This mode supports generic detectors using `python_sources()`; explicit files
replace its SDK-specific production/test directory selection. Checks that inspect
SDK layout, deployment artifacts or fixture paths through the source root are
not consumer checks. This is not a whole-repository compatibility assessment;
choose the detector module appropriate to the selected code. Consumer imports
and dependencies need not be installed.
