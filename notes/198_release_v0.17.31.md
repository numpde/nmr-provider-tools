# provider-core 0.17.31

The SDK host tools report an unconfirmed selector change as unknown when a
release update fails.
A publication can take effect before a later acknowledgement fails, so a missing
confirmation no longer implies that the selector stayed unchanged. The original
error and failed operation record remain available.
