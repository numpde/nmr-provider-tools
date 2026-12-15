# provider-core 0.17.47

`make qualify` and `make up` now report missing or stale builds together
before starting probes or changing services. The report lists the profiles
whose inputs matched and the affected services for each missing build.
It includes the build command and the first failed input checks. Find the
same report in `logs/image-selection.log` under the failed operation.

The host tools render the selected Bake targets together and check each
profile once, even when several services share it. Corrupt evidence still
stops selection immediately. No images are built automatically.

Provider runtime dependencies and scientific processing are unchanged.
