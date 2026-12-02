# Provider core 0.12.2

The authenticated acquisition source archive now includes the shared host run
and operator helpers. Providers can pin that archive and call its helpers
directly instead of maintaining independent copies. Updating this source pin
does not require changing a provider's runtime SDK or scientific Python version.

The host helpers retain dated inputs, logs and actual outputs, offer recent
successful profiles and wheel caches, and bound completed filesystem output.
They take the owning checkout root explicitly and do not persist a second
history of typed choices or proxy credentials.

The common image-retirement gate refuses unresolved work for the selected
engine, including legacy work whose engine is unknown. IID presence or absence
does not establish settlement; that remains the original operation owner's
responsibility. Provider adapters must use this gate under their checkout image
lease. The archive alone does not migrate or activate existing deployments.

Provider runtime behavior, dependencies and scientific algorithms are unchanged.
