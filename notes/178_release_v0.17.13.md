# SDK 0.17.13

Acquisition gateway startup uses the shared credential-scrubbing logging owner. HTTP, SOCKS5 and SOCKS5H proxy URLs now start through the actual command path; malformed or private URLs are rejected before socket/readiness publication. The extracted-bundle qualification exercises every accepted proxy scheme, together with system and named-interface routes, and checks safe startup rejection across both output streams.

Local offline image builds record the identity of runnable image contents without embedding a new per-build OCI attestation into that identity. Native provenance remains in the operation's existing Buildx metadata. This prevents cache-hit builds with identical runnable contents from acquiring different image IDs solely because their build witnesses changed. Exact Docker image admission, current source/hub/lock selection and failed-build reconciliation retain their existing owners.

The maintained `make tests/images/identity DOCKER_CONTEXT=<context>` lane uses an already-acquired immutable base and three real offline builds. It proves that equivalent inputs preserve one admitted ID, changed contents change the ID, provenance remains recorded, and unprivileged workers read the expected contents. The existing operation owner retires its temporary images and workers. This lane is part of the normal test aggregate and performs no acquisition or global pruning.

Shared proxy code is formatted with Ruffer, with useful naming, type and documentation findings resolved while preserving callable keywords, protocol diagnostics, deadlines, half-closes and readiness semantics.

Adopt the shared host tools with `make hub/update VERSION=0.17.13 NETWORK_INTERFACE=<local-device>` followed by `make hub/verify`. Provider runtime SDK locks and scientific settings may retain their selected versions.
