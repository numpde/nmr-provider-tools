# SDK 0.17.21

Shared Make entrypoints now remove `BASH_ENV` before starting Bash and disable
automatic remote rc-file loading. The same startup rule covers ordinary recipes,
maintenance commands and Make's parse-time shell discovery. Existing strict
execution flags and authenticated-release ownership remain in place.

A native Makefile fixture exercises discovery, a normal recipe and `hub/verify`
in an isolated checkout under both SSH metadata and an environment startup hook.
The regression fails on the preceding entrypoints and passes with the correction.

This is a host-tool patch. Provider runtime dependency pins can remain on the
qualified 0.17.20 wheel; runtime and scientific behavior are unchanged. Adopt the
shared tools and generated bootstrap through
`make hub/update VERSION=0.17.21 NETWORK_INTERFACE=<local-device>` and
`make hub/verify`.
