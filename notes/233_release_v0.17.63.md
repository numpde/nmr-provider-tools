# provider-core 0.17.63

The shared host tools can now verify recovery of a locked Debian package
set in an empty pool with `make packages/acquire-debian`. The command skips
Python downloads. A failed download points to the private operation log
with the package, version, URL and original cause.

Offline checks can run alongside other checkout readers. Builds and package
writes still require exclusive access. Provider runtimes need no migration.
