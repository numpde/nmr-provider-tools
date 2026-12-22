# provider-core 0.17.59

JobService reports an unexpected preparation exception as `preparation_failed`
after the session confirms cleanup and a fresh API read confirms the attempt
is still active. The diagnostic reference connects the Job message to the
operator's protected error details. The service can then take the next Job.

Providers must start the requested calculation only in `execute()`. Uncertain
outcomes stay held. Direct controller and executor callers keep their existing
recovery policy by default. No deployment setting or worker protocol changes.
