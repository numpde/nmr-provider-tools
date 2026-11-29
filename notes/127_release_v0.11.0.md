# Provider core 0.11.0

Upload files can now expire while the API provider process is stopped or dead. The provider streams bounded HTTP chunks to its scientific worker; an independent native runner owns the fixed expiry deadline and can stop the worker, reap it and remove its files. The provider holds no source-file descriptor. Verified transfer receipts survive cancellation and late caller-budget refusal.

`UploadWorkspace` now requires the source owner returned by `AnalysisCalls.source_workspace(expires_at=...)`. Start the corresponding runner with `--source-cache`, pass that source owner with `uploads`, an aggregate `retirement_seconds` reserve and `retire_readers=calls.close`, then await `workspace.open()`. Caller-created directories and the separate `file_retirement_seconds` argument are removed from this interface. The original analysis must settle before a warm workspace closes. Uncertain work is retained and never replayed.

The source-cache profile currently supports Linux x86-64. It permits threads sharing the worker's descriptor table but refuses independent child-process creation before loading scientific code. Contributions must still join their source-reading threads. Ordinary worker descendants are retired with their process group; this is separate from the cache-only process-creation restriction. Model hosts that do not own source files need not enable that restriction.

This deadline requires the native runner and operating system to remain running. It does not promise deletion while a host is powered off or after the runner itself is killed. Deployments must supply storage with the appropriate container or host lifetime and cleanup before readmission. The runner refuses nonempty scratch after restart and does not reuse monotonic deadlines across reboot. Acquisition credentials are not sent in source RPCs, but workers still inherit the runner's deployment environment.

Python 3.14, nmr-diagnostics 0.1.1, the structured failure API contract and third-party dependency selections are unchanged. This release does not deploy providers or alter scientific-model calculations.
