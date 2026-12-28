# provider-core 0.17.64

Host tools can now close an interrupted BuildKit cache collection with
`make operations/reconcile DOCKER_CONTEXT=<context> RUN=<dated .in-progress name>`.
The original engine must be reachable. The command checks for active owners,
container borrowers and dependent runs before marking the wrapper abandoned.
It preserves the logs and leaves the original exit status and prune result unknown.

Provider runtimes need no migration.
