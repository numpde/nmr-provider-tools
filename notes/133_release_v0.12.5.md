# Provider core 0.12.5

Job offerings can now supply their own pre-START cooldown without blocking other offerings. The existing service-wide cooldown remains available for genuinely shared admission constraints. Deferred Jobs stay unattempted and are revisited through normal feed cursor traversal; a deferred pass is paced rather than busy-polled.

Mixed-input offerings can supply an input-specific readiness callback. The SDK reads one bounded, verified input after checking capacity, then rechecks stop, host availability, claim ownership and capacity before START. Eligible Jobs transfer that same verified input to the Attempt without a second GET. Deferred input bytes are discarded, so typed work can progress beyond a page of cooled prose Jobs without a payload cache. Scientific preparation and execution retain their original post-START boundary.

A Job that leaves provider selection between feed and input read can return the API's nondisclosing `resource_not_found` problem. Only the latest retired refusal for the exact input GET and analysis-kind query permits skipping that entry. Other input-read failures preserve their existing one-shot propagation and cleanup behavior; this release does not add implicit retries or treat arbitrary 404s as stale selection.

Regular SDK integration now qualifies scratch copies of all four standalone examples against the exact candidate dependency, preserving API extras, scientific dependencies and source files. Checked-in example release pins no longer block candidate qualification. The regular integration lane includes these examples; package release qualification still reports its own narrower SDK test inventory separately.

Consumers must adopt the released wheel through their normal acquisition flow and bind the callbacks to their existing routing and cooldown owners. This release alone does not update any running provider, change scientific dependencies, or qualify protected CUDA profiles.
