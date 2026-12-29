# NMR provider host tools 0.17.69

An interrupted offline `packages/check` could block image retirement
even after a later check passed. Inspect the reported containers on the
original engine. Once the clients and workers have stopped, run
`make operations/reconcile DOCKER_CONTEXT=<context> RUN=<dated .in-progress name>`.
The original result remains unknown. Run `packages/check` again if
you still need to verify the artifacts.

Adopt with `make hub/update VERSION=0.17.69 NETWORK_INTERFACE=<host-network-device>`
and commit the host pin and bootstrap. Existing SDK locks remain valid.
