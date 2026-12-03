# Provider tools 0.13.1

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
