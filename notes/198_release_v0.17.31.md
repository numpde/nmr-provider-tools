# provider-core 0.17.31

Image helpers capture declarations on first use and reuse them across profiles.
Tests and checkpoint checks render Compose and Bake from the same captured
declaration.
An incomplete capture cannot become the declaration reused by a later call.

The SDK host tools report an unconfirmed selector change as unknown when a
release update fails.
A publication can take effect before a later acknowledgement fails, so a missing
confirmation no longer implies that the selector stayed unchanged. The original
error and failed operation record remain available.

The process-host context manager retains subclass type information. Errors for
contribution classes defined inside a function now explain that the class must
be defined at module scope.
