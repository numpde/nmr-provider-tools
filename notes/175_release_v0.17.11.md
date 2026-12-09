# SDK 0.17.11

OS package acquisition publishes the exact archive set selected by APT for the captured base and pinned direct package intent. It reuses matching cached bytes through a read-only worker mount, downloads into operation-owned scratch, and verifies the selected bytes before publishing immutable cache objects and the latest selection. Existing filename-to-digest cache manifests remain readable. A failed APT download preserves the prior published set for offline builds.

APT uses a private copy of the base image's installed-package state so its frontend lock stays writable under the existing host-mapped worker identity. Cache publication uses the shared cooperative controller: its atomic writes and temporary cleanup finish before a pending cancellation is reported. Cancellation during publication can therefore finish the cache update before returning the signal status.

Recorded shell operations explicitly supply `ROOT OPERATION PROFILE [OUTPUT]`; the retired two-argument implicit-test shortcut is removed. The one-argument anonymous scope remains available. An unknown `TEST_SUITE` reports the choices declared by the selected repository, and OS archive mismatch diagnostics cover both fresh and cached sources.

Adopt the host tools with `make hub/update VERSION=0.17.11 NETWORK_INTERFACE=<local-device>` followed by `make hub/verify`. Provider runtime SDK locks and scientific deployment settings can remain at their selected versions.
