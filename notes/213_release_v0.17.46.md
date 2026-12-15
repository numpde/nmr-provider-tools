# provider-core 0.17.46

If the deployment comparison fails, `make up` exits before restarting a
provider. The shared host tools decide whether to leave services alone, stop
the provider or verify a previous stop from one checked Compose snapshot.
Both `up` and `down` still require a fresh clean exit before replacing or
removing an existing provider.

Deployment, status and recovery checks now match Docker inspection results
against the full container IDs they requested. An incomplete inspection stays
partial. If Compose already completed, the operation record preserves that
fact even when the subsequent inspection fails.

Offline startup probes now use the same image lookup as provider adapters.
Each service keeps its own file grants and verified image when inspection
arguments change order.

These changes affect host tools. Provider callbacks, runtime dependencies
and scientific processing are unchanged.
