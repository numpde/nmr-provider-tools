# SDK 0.17.12

The interface-bound acquisition proxy retransmits a DNS query once when its first receive times out. It keeps the same connected socket, selected interface, configured DNS server, question and transaction identifier. Both receive attempts share the existing absolute query deadline of at most three seconds; the surrounding connection budget is unchanged. Connect/send failures, malformed replies and replies arriving after the deadline retain their existing failure behavior.

This addresses a ProArt acquisition failure where the proxy returned HTTP 502 after its selected DNS server timed out. A real UDP regression drops the first query and verifies recovery with the same client socket and wire bytes. A silent-server check preserves the original deadline. This does not promise recovery from a persistently unavailable resolver.

Adopt the shared host tools with `make hub/update VERSION=0.17.12 NETWORK_INTERFACE=<local-device>` followed by `make hub/verify`. The acquisition bundle carries the correction; provider runtime SDK locks and scientific settings may retain their selected versions.
