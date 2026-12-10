# SDK 0.17.20

Image retirement reconciles images that disappear during cleanup through fresh
exact-ID observations. Failed removals retain their command evidence; cancellation
keeps its original status and stops further dispatch. Successful absence checks
do not claim that this invocation removed an image.

The GitHub publisher finds existing drafts and identifies a created release by
its stable ID. It verifies the exact uploaded asset roster and every qualified
byte before publishing that ID, then verifies the publication response. Failed
or ambiguous observations stop without an automatic retry.

Process-host observation, cleanup and execution-settlement interfaces now state
their existing return contracts. Source workspaces have one pending-work fact;
scientific socket closure remains with RunnerSession after channel I/O retires.
The shared `provider_core.hello_publisher.fixed_hello_retry_policy` binds recovery
to the actual API's authorization and preserves each caller's selected delay.
Custom retry policies retain their existing seam.

Owned Bash recipe shells skip automatic SSH rc-file loading. Cold identity probes
use linux-idmap 0.3.6, which reports safe operation names and numeric exit or signal
status with command arguments and output redacted. Diagnostics remains 0.1.3.

Adopt authenticated host tools with
`make hub/update VERSION=0.17.20 NETWORK_INTERFACE=<local-device>` and
`make hub/verify`. Runtime consumers select the issued SDK wheel through their
existing package owners and refresh each complete declared environment.
