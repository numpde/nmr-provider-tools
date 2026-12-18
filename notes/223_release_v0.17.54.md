# provider-core 0.17.54

Job messages now show the interpretation service's advice once when a
provider wraps the failure. Independent input details and the diagnostic
reference remain available. The structured diagnostic and operator evidence
keep the original cause.

Providers that build their own diagnostic snapshot can pass the native
exception and a capture function to `AnalysisFailure`. The SDK selects
advice before capture. Use `service_context` to state what did not run
when the service advice replaces the fallback message. If capture fails,
the Job retains the advice and reports that the diagnostic is unavailable.

Adopt the runtime wheel and rebuild affected images to use this change.
Updating host tools alone leaves the running providers unchanged.
