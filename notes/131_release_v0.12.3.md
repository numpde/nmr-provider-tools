# Provider core 0.12.3

A managed interpreter can now retry unconfirmed model retirement when its owner
explicitly calls retire again after a failed cleanup has finished. Concurrent
callers still join one cleanup task, successful retirement remains cached, and
accepted tool results remain held. This restores the recovery behavior needed
by providers that retain an accepted result while an endpoint is unavailable.
It does not add an automatic retry loop or start another conversation.

The authenticated acquisition source archive also exposes verified small public
HTTPS artifact acquisition through its existing public-release adapter. A
URL/name/SHA-256 declaration and caller-selected pool identify the artifact.
Cached and downloaded bytes are bounded to 8 MiB and verified before use or
atomic publication. Failed downloads leave no published partial artifact;
invalid cached artifacts are refused. The caller still owns route selection,
worker lifetime and the writable pool. Existing SDK release-archive downloads
keep their separate caller-authenticated contract.

The shared JobService `pre_start_delay_seconds` hook already waits before
discovery and START; this release does not introduce a new dispatcher or
readiness mechanism. Consumer adoption, native
pairing and deployment remain separate qualification steps. Scientific models,
input-decoding algorithms and existing provider configuration are unchanged.
