# SDK 0.17.4

Tests, checkpoint sanitization and deployment select successful build outputs matching each role's current source, recipe and complete dependency environment. Unrelated commits and failed attempts leave unchanged successful images usable. Deployment probes and Compose startup use the same immutable image IDs, so changing a mutable image tag during preflight cannot change what starts.

The shared runner recipe uses an owned empty primary context because its source comes from named contexts. Domain Dockerfiles still require their declared primary source. Explicit Gitlink contexts export the parent-pinned commit without resetting or depending on the developer's checked-out submodule revision.

Package, test and deployment identity probes grant the operation's retained hub bytes. Publication prints the exact consumer pin from the verified release record, including the manifest embedded in the archive.

Isolated Compose operations retire their disposable project volumes together with their containers. Explicitly external scientific assets remain external; failed teardown retains the unresolved operation instead of publishing success.

Runtime SDK library logic and scientific policies are unchanged. Complete provider builds, scientific checks and host deployment acceptance remain consumer responsibilities.
