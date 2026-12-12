# provider-core 0.17.28

Package capture and current-image matching now use one declaration normalizer.
Resolution tools remain outside installed image identity. Builds stop writing
unused external-image arguments and resolver files.

Repeated compatible stages with identical lock bytes use the newest run
automatically. Distinct pending locks still require a real operator choice.

Repository checks use the existing shared checkout capture directly through one
read-only mount. The second source copy, recursive census and exposure manifest
are removed. Native cache inspection and direct Git privacy checks remain.

Image retirement reads checkout ownership once under its exclusive lease and
refreshes live engine facts before each removal. Individual reference removal
uses private producer tags or owned immutable digests. Public mutable tags use
the inspected image ID, rechecked after releasing private aliases in the same
run. Multiple remaining public tags keep an image retained.

The shared cache preflight and opt-in cleanup also cover operational Python.
Runtime API contracts, exact dependency selection and recovery are unchanged.
