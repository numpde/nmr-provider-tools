# Provider tools 0.14.0

Ordinary exceptions now follow the operator diagnostic categories, including decoded worker failures. Remote messages and exception notes require `external`; reviewed owner facts use `operator`, while Job and Attempt references use `input`. Credential redaction and failure graph identity remain in force. The traversal passes its node budget and cycle map explicitly instead of mutating a nonlocal counter.

Reporting settings can include namespace logging thresholds. The default level applies to other loggers, and the longest matching dotted namespace selects the configured output threshold. For example, this keeps application INFO events while dependencies use WARNING:

```toml
[logging]
level = "WARNING"

[logging.namespaces]
my_provider = "INFO"
"provider_core.runner" = "INFO"

[diagnostics]
operator = ["public", "input", "operator"]
job = ["public", "input"]
model = ["public", "input"]
```

Each configured namespace also sets that named logger's admission level. An explicitly stricter descendant logger can still suppress events, and dependency-owned handlers and propagation settings retain normal Python behavior. The SDK handler filters propagated events and restores its named overrides when replaced. Configure process logging at startup or between analyses in a worker that runs one analysis at a time; operation snapshots do not isolate the root logger for concurrent Attempts.

`AnalysisCalls(..., reporting=settings)` and both hosts' `open_analysis(..., reporting=settings)` now accept an existing reporting snapshot. A supplied snapshot is retained unchanged without calling or replacing the host's settings loader; process-backed analyses also transfer it to the scientific worker. Omitting it loads the host's current settings once when the analysis opens. Reused workers receive each analysis's captured logging and diagnostic policy.

Existing level-only logging configurations remain valid. Use matching controller and worker releases when enabling namespace settings so both ends understand the added configuration.

Observed worker crashes now require the operation's reporting snapshot and known diagnostic secrets when created. Their public failure inherits that context and the original protected evidence. `AnalysisFailure` also accepts independently admitted `ProtectedEvidence`: its exact scientific record stays separate from the typed diagnostic used for Job, model and operator projections. Encoding ordinary wire values no longer loads reporting settings; classified errors share one lazily acquired snapshot for the encoded graph.

Provider startup and service lifetimes capture their reporting policy before starting work. Later startup, discovery and shutdown reports reuse that policy even if its source becomes unavailable. An initial settings failure produces an explicitly identified PUBLIC-only emergency report and propagates the original failure; it does not start work under substituted defaults. Ordinary standard-library exception logging remains a restricted bootstrap path. Configured rich details require an explicit operation-bound diagnostic projection.

Shared delivery owns a reporting snapshot from its admitted configuration. Its existing outbox severity and canonical diagnostic categories apply together; a successful reload replaces both, and a failed reload retains the last admitted policy. Generated frozen delivery configurations now include a required reporting table, so regenerate them through the maintained deployment owner when upgrading. Queue contents and publication ownership retain their existing contracts.

The host deployment helper now resolves declared configuration files and read-only configuration directory binds through one owner. Bounded capture refuses links, nonregular files and oversized inputs before dispatch. Provider adoption, configuration-directory cutovers and running deployments are qualified separately from this SDK release.
