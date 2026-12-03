# Provider tools 0.12.8

The host archive now owns the common deployment lifetime. One checkout lease
covers captured Compose selection, configuration admission, confirmed provider
retirement and the final up/down operation. Offline probes use the existing
acquisition owner. Cancellation joins that owner; missing retirement evidence or
an uncertain mutation leaves the dated run unfinished. A successful Compose
operation remains recorded even if later private-client cleanup fails.

Provider adapters supply their Compose arguments and scientific admission:
selected image identities, contract relationships, source-capacity checks and
role-specific configuration commands. The shared service projection preserves
execution restrictions and explicit read-only file/checkpoint grants. It does
not inherit deployment networks, start dependent services, or grant runtime
socket/state volumes by default. External checkpoint volumes must already exist
and are mounted without image-to-volume copying. Unsupported execution grants,
including unrepresented GPU reservations, refuse before worker creation.

Consumers replace their local deployment lifecycle through the ordinary pinned
host-archive updater. The runtime package implementation is unchanged from
0.12.7, so this host correction does not require runtime wheel or scientific
dependency upgrades. Source adoption, actual probe qualification and local
deployment acceptance remain separate consumer gates. ProArt services and
protected CUDA profiles are outside this rollout.
