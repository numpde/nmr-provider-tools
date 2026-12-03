# Provider tools 0.13.0

Reporting settings now belong to an operation. `ReportingSettings.load()` reads
current settings when an operation begins; its analyses, model conversations,
child workers and failure reports keep that copy until the operation finishes.
Long-lived services retain the loader so later operations can see changes.
The SDK no longer stores mutable process-wide reporting settings or redactors.

Logging severity and diagnostic disclosure remain separate. `[logging].level`
selects ordinary log events. The independent `operator`, `job` and `model`
lists in `[diagnostics]` select which categories each reader can see. Credentials
are always redacted. Job and model outputs retain their source checks; private
operator reports follow the configured operator categories.

Supply an existing operation's settings to its child work. Standalone reports
load their own settings once. Tool rejections preserve redacted evidence until
their conversation decides what to retain. Retry reports use their analysis's
settings even if the source changes while work is running.

Endpoint factories now receive a `reporting` keyword in addition to
`exchange_seconds` and `connect_seconds`. Custom factories must accept that
argument and pass it to any SDK child transport they create. Scientific workers
receive the selected settings with each new analysis, including reused workers.
These changes require matching controller and worker SDK versions.

Root logger configuration remains a process-startup responsibility. Changing
its handlers or severity for a new Attempt would also change logging for other
Attempts still running in that process. A worker running one analysis at a time
can reconfigure between analyses.

The standalone acquisition proxy sets up logging through the existing standard
library module, so it can start before the SDK's runtime dependencies exist.
Shared callback contract tests and policy-change tests cover these handoffs.
