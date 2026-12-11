# provider-core 0.17.25

Abandoned build, test and deployment wrappers now use the existing exclusive
checkout lease to exclude maintained native owners. Their anchors retain this
lease after wrapper death. Unrelated Docker clients no longer block recovery
merely because of their process name. Complete selected-engine container,
input-borrower and dependency checks remain required; recovery preserves the
original exit status and effect outcome as unknown.

An unavailable checkout lease now reports the requested mode, checkout and
native lock status with guidance to let active owners retire before retrying.
The temporary-busy exit status and automatic cleanup deferral remain unchanged.

SDK test runs now use the shared test retention and recovery policy. Successful
legacy SDK test captures receive the same compact retention as current tests;
failed, unfinished, borrowed and release inputs remain protected.

The scientific process host delegates channel, source, analysis and cleanup
work to private owners while preserving its public imports and lifecycle
contract. Scientific settings, package dependencies and operator limits are
unchanged. Consumers needing only the host-tool recovery correction can update
their host-tool pin independently of installed provider runtimes.
