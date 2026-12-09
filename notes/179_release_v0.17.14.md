# SDK 0.17.14

Operation JSON updates use private, unique staging files. A killed writer no longer leaves a fixed pending filename that blocks later writes. New run directories become recognized only after their inputs, logs and request are initialized; their roots are owner-only. Interrupted hidden staging remains evidence without poisoning ordinary run selection or cleanup.

Release removal atomically detaches the exclusively leased canonical cache entry into its removal operation before recursively deleting payloads. An interruption can leave private removal evidence, but no partly deleted digest-named installation. The operation distinguishes confirmed detachment from confirmed cleanup; a later setup can reinstall authenticated bytes. Historical unknown outcomes remain unknown.

Checkpoint downloads reuse a complete, checksum-verified partial without another network request and restore owner writability before resuming an incomplete partial. Existing checksum, route, size and deadline controls remain unchanged.

Checkpoint maintenance workers hold kernel leases on their mounted volume inode through their actual process lifetime. Initialization, download and sanitization are exclusive; verification permits concurrent readers. The progress watcher remains unlocked. This changes maintenance admission, not provider Job concurrency, and adds no lockfiles or runtime dependencies.

Maintained repository checks cover real killed writers, publication failures, interrupted removal and authenticated reinstallation, extracted POSIX transfer recovery, cross-port worker exclusion, concurrent verification, and hard-death lease release. Touched Python modules are formatted with Ruffer and their useful top findings addressed.

Adopt with `make hub/update VERSION=0.17.14 NETWORK_INTERFACE=<local-device>` and `make hub/verify`. Provider runtime SDK locks and scientific settings retain their existing selections.
