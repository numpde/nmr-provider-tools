# provider-core 0.17.52

Update the provider runtime wheel to recover from transient failures while
reading Job input and reporting execution phases.

Before START, a retryable input read pauses polling for at least the feed
interval and any longer server delay. The provider can then continue with
the rest of the page. A later scan can pick up the deferred Job. No Attempt
or cached input is left behind for that Job.

After START, providers using observation recovery check the same Attempt
before retrying an input read. The initial check and input read share the
existing observation deadline. If a preparing or running update cannot be
confirmed after a retryable failure, the service checks the Attempt before
continuing. Neither START nor the phase update is repeated. Condition
updates still require acknowledgement.

Enable INFO for `provider_core.job_service.recovery` to see recovery
notices without routine Job logs. The first successful input read after
a failure may be for a different Job. Retry notices omit Attempt records,
fingerprints and response bodies. Discovery and Hello warn on the first
failure, when the count doubles and when the cause or server delay changes.

Update the host tools for recovery instructions when an offline wheel
check fails. The instructions identify the captured selection and explain
how to find the acquisition command for the recipe.

After successful qualification or deployment, cleanup releases the
source copies used to compare images once no operation borrows them.
Image decisions, build records and failure evidence remain available.

The shared delivery image selects provider-core 0.17.51. Provider wheel
updates do not require a delivery restart.
