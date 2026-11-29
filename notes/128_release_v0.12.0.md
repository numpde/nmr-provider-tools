# Provider core 0.12.0

Deployment tools can now reject contradictory source-storage settings before stopping a provider or changing its grants. `provider_core.deployment_capacity.require_source_capacity` compares retained-upload, parser-staging and working allowances with the selected reader's rendered scratch mount and memory limit. Callers obtain these policies from the selected provider and native images, rather than copying their defaults into host tools.

The check resolves the mount covering the actual runner scratch path. It refuses missing or unbounded storage, read-only or persistent mounts, and nested mounts that split the scratch tree. It supports normalized Compose byte counts and fixed Linux tmpfs size suffixes. Capacity details remain operator-only diagnostic facts.

The allowances must fit both scratch and the container's finite memory limit. This consistency check does not reserve memory, enforce a separate working-files quota, predict model RSS or guarantee that every parser expansion fits. Runtime filesystem exhaustion and memory pressure remain operational failures. Providers without source staging need no source budget.

Python 3.14, nmr-diagnostics 0.1.1, dependency selections and runtime source-cache interfaces are unchanged. This release adds deployment validation; it does not start providers, alter scientific calculations or change source expiry.
