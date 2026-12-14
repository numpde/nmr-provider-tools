# provider-core 0.17.44

Shared host release downloads now enforce a caller-owned byte budget and reject
incomplete declared HTTP bodies before selecting their bytes. Tool verification
uses the digest computed during the bounded transfer, avoiding a second read
under a different fixed limit.

Source admission bounds metadata, offline archives, ordinary and growing files,
and payload reads whose size claims come from unpinned manifests. Archive
admission authenticates compressed bytes, bounds gzip expansion before parsing,
and checks individual and aggregate logical member sizes before extraction.
The existing versioned `[acquisition]` TOML defaults own these budgets and the
release socket timeout. They do not describe a process memory ceiling or an
overall transfer deadline.

Generic allocation-limited checks cover oversized files, forged claims, growth,
compressed expansion and sparse logical payloads. Existing integrity checks,
retained failure evidence and publication ownership remain in place.

Provider runtime behavior, dependencies and scientific processing are unchanged.
