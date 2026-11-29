# Provider core 0.8.0

This release requires Python 3.14 and the published nmr-diagnostics 0.1.0
contract. Upgrade provider and scientific-worker environments together where
their protocol carries the new diagnostic snapshots.

Owned errors retain deferred template facts, original causes and occurrence
identity. `AnalysisFailure` takes `error=original_error` or a captured snapshot;
its producer-owned `ErrorCode` and short literal message still choose the
scientific outcome. Success uses `EncodedPayload`, and correctable tool
rejections retain the original diagnostic rather than flattened error text.
Codec rejections retain their reviewed constraints and native cause once;
API failure and model correction reuse that same occurrence. Field paths can
include submitted keys, so those explanations require an INPUT grant.

The SDK binds output to the actual acknowledged Attempt or admitted source.
Useful authorized input facts reach API/model corrections, while operator
locations and operational facts remain in the operator projection. Configured
credentials, foreign origins and unreviewed native prose are withheld. Native
workers do not acquire optional API/signing dependencies to capture failures.

Retry warnings preserve typed causes and receipt facts without copying source
text. Upload URL refusals omit opaque capabilities; native Unicode failures
retain numeric offsets without exposing arbitrary codec/reason strings. The
generic repository check flags diagnostic flattening and requires narrowly
reviewed encoder/output exceptions to cite existing tests.

The current API still stores a failure code and bounded message. This release
correlates that message with operator evidence; it does not add structured
diagnostic persistence or an API graph-read endpoint. The known schema gap
remains an explicit expected-failure fixture. Diagnostic output failure does
not change a known scientific outcome, replay work or release an uncertain
claim. Publication does not update a deployment.

Upload workspaces now require an explicit fixed removal deadline. They stop
admission with a reserved teardown interval, cancel and join active source
operations, and automatically stop readers and remove files. Composition must
provide deadline-bounded stop/kill/reap and check workspace admission at actual
reader dispatch. Missed deadlines and unconfirmed cleanup remain explicit
failures, rather than successful cache expiry. Transfer receipt facts remain
available for provenance after removal.

Classified startup/process errors now retain the original diagnostic occurrence,
causes, callsites and deferred fields through the private scientific channel,
while preserving registered control error families. Ordinary exception display
uses only the shared PUBLIC view. `serve_provider` now requires configured
`diagnostic_secrets` before resource startup and reports startup failures through
the bounded operator sink without granting Job INPUT disclosure.
