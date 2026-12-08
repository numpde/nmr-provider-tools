# SDK 0.17.9

Provider startup can share `ConfigurationSnapshot.load(source)` to capture its configuration document and exact provenance bytes once. Existing preflight callers can decode already admitted bytes with `from_toml`. Storage replacement belongs at this shared acquisition boundary; execution receives settings rather than a storage client. Existing reporting acquisition scopes are unchanged.

`ServiceAdmissionSettings` decodes explicit preparation and live-Attempt limits from the existing service tables. It retains `LiveAttemptLimits` as the limit owner and shares preparation validation with `JobService`. Providers preserve their current limits, worker topology, and service-lifetime capture semantics.

The consumer checklist and critical review record are in `171_shared_admission_settings.txt`. Release preparation must qualify the exact wheel and source artifacts before public adoption.
