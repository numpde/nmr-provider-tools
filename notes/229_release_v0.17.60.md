# provider-core 0.17.60

Host tools now lock Debian packages against signed snapshots. Each declared
base and architecture gets a reviewed archive selection. Offline checks and
builds use the exact sizes and SHA-256 hashes from that lock. Acquisition
repairs missing or damaged archives without contacting a live APT index.

When adopting this release, replace an existing `os-packages` path with a
mapping containing `lock` and a list of direct `packages`. Use
`make packages/lock DEBIAN_SNAPSHOT=YYYYMMDDThhmmssZ` with a past UTC cutoff,
then acquire and check the profile. Refresh this cutoff to take security fixes.
Python locks and running provider processes need no changes.

The shared image recipe installs platform wheels before Debian archives.
A Debian refresh can now reuse large native and CUDA installation layers.
