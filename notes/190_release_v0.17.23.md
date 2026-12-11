# provider-core 0.17.23

Shared deployment status now observes the exact installed SDK and selected image,
checks declared worker readiness through the SDK's process-status owner, and
checks provider connectivity with a read-only authenticated API request. Service
contracts live beside their existing Compose declarations. Missing, unsupported
and failed observations remain distinct; reports omit credentials and arbitrary
application output.

Normal deployment retries compare complete service membership, immutable images,
service declarations and bounded startup-file identities before repeating work.
Matching deployments need no repeated provider stop or Compose up. The existing
native recovery owner can close an abandoned wrapper only after checking current
borrowers and clients; its original exit status and effect outcome stay unknown.
Cleanly stopped providers can resume without another stop command.

Startup identities use the configuration snapshot's backend revision and the
service's ordinary file grants. Local file generations distinguish replacements
and edits that restore old bytes, without another content read. Scientific data volumes keep their existing
update owners. No scientific requests, model changes, new concurrency settings
or unrelated dependency upgrades are introduced. Declared probes require both
the updated host tools and runtime; older undeclared services remain supported
with explicitly unavailable readiness observations.
