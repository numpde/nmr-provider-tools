# Provider tools 0.15.3

AnalysisFailure includes known secrets from its separately admitted input views when capturing the main error and generating protected diagnostic evidence. Version 0.15.2 already scrubbed these secrets from final Job/operator projections, but a source-only known credential could remain in the earlier generated private evidence. The correction moves that existing redaction knowledge to capture time; it does not broaden source disclosure or alter explicitly supplied ProtectedEvidence.

The installed regression first reproduces the retained-credential defect, then checks both the captured error under permissive categories and its encoded evidence. Source identity, ordinary useful facts and final source-bound projections remain intact. Existing supplied-evidence identity checks remain applicable. Current Mol and SECS adapters supply matching source/parent secrets; this closes the broader SDK contract before further consumer adoption.

This patch retains the 0.15.2 source-view API, paired API receiver, Python requirement and dependencies. Qualified artifacts and exact test results are recorded by the maintained release owner; consumer acquisition and local runtime acceptance remain separate obligations.
