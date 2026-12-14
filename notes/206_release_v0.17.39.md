# provider-core 0.17.39

Retained operation records now own the successful-output scope predicate used by
output lookup, current-build selection and borrowed producer selection. Those
callers retain their own ordering, missing-output handling and checkout leases.

This removes three independent copies of the same success and
operation/engine/profile rule. Reuse still requires matching source, dependency,
producer, SDK and effective build-plan evidence. This is a host-tool change and
does not require updating installed provider runtime dependencies.
