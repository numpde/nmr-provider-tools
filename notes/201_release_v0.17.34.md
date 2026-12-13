# provider-core 0.17.34

Shared host tools bind deployment image observations to the exact admitted image
requests before probes. Engine response order no longer assigns service roles.
Missing, unexpected, malformed or conflicting observations stop the operation
before probe creation or deployment mutation. Shared image references must agree
with every admitted role that uses them.

Image inspection publishes a JSON map keyed by the original requested image
reference. The common role projector requires an explicit role iterable and
reports missing role observations. SDK startup digest probes use the same keyed
handoff. Repository-qualified immutable references resolve through the existing
acquisition owner so manifest digests are not confused with Engine image IDs.

Provider adapters must adopt the host archive and the new fact reader together.
The six maintained adapters are migrating in the same update. Chef manual
execution also uses shared current-image selection and observation binding.

These changes affect host orchestration. Installed provider and model dependency
locks do not need updating for this release. Model image rebuilds and production
deployment are separate operations and are not claimed by this migration.
Current-image admission retains its same-host-release requirement for build
evidence. Matching build outputs are still required before a later deployment.
