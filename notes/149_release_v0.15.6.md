# Release v0.15.6

Enabling operator or external detail in Job text now preserves the structured public and current-Job input diagnostic. Previously, the text category list was also passed to the narrower structured projector. Its protocol refusal replaced the graph with “Structured diagnostic projection unavailable”.

The existing Attempt owner now applies each view's contract: Job text follows the configured destination categories, while the structured v1 graph admits public and authorized input facts. Both the primary diagnostic and separately admitted source views use that rule. Source correlation, credential redaction and output bounds remain with their existing owners.

The regression first reproduces the projection refusal, then verifies permitted text detail, useful structured source facts, withheld unsupported graph fields, credential removal and foreign-Job exclusion.

The maintained release owner qualified source revision `2e34090b`: 1,399 unit tests with four workers, 18 contract, 352 integration, 18 rebuilt-contract and 319 native tests passed. The nine public assets and their qualification logs belong to `release-artifacts/v0.15.6`; generated immutable package index `3fff46da` selects this wheel for regular consumer acquisition. Host archive adoption and running SDK adoption are separate steps recorded in [the common-floor checklist](141_common_provider_floor_checklist.md).
