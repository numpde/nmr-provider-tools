# provider-core 0.17.26

Operational SDK defaults now ship in `provider_core/defaults.toml`. Deployment
settings override them through the existing captured configuration and typed
owners. The package and cold proxy bundle include the same immutable resource.
Protocol, serialization and fixed safety bounds retain their owning contracts.

Each offering can configure its per-Attempt terminal request allowance. The
same value reaches capacity precheck and claim reservation. Service admission
refuses configurations that cannot admit each offering independently, before
creating API clients. START recovery clocks and discovery page size are also
configurable, with the existing same-request replay safety bound preserved.

Scientific hosts now configure their ordinary control exchange deadline.
Configured process payload limits must fit the wire contract, and configured
result reservations must fit their host. Startup, source and cleanup deadlines
remain separate absolute budgets.

Proxy header, connect, DNS and relay clocks and proxy/outbox reload intervals
are configurable. Accepted connections retain one settings revision through
queueing and execution. Outbox intake capacity is applied before task creation
and reaches both the native listener and reload path.

Relative duration settings reject values beyond native wait representation
before work starts. Integer metadata and absolute deadline contracts keep
their existing meanings. Health intervals and timeouts accept positive
durations supported by the native waiting APIs.

Generic installed-package checks flag policy defaults and literal composition
overrides, including named and positional values. Behavioral regressions vary
settings and observe reservation, deadline, reload and intake owners. This
release preserves existing default values.
