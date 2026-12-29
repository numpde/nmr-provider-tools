# NMR provider host tools 0.17.68

The image selector now checks the source inventory and Bake plan against
the original build request before reusing a retained image. A mismatched
record stops selection, even if its contents match the current checkout.
Inspect the named record and original request. Preserve both for diagnosis.

Run `make hub/update VERSION=0.17.68 NETWORK_INTERFACE=<host-network-device>`
and commit the host pin and bootstrap. Existing provider-core 0.17.66
locks remain valid. No SDK update is required.
