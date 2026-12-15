# provider-core 0.17.49

The host tools now warn during `make qualify` and `make up` when the
provider status label selects a different configuration path from the
startup command. They also warn if the labelled path cannot be mapped
to one read-only configuration source in the rendered Compose project.

The warning leaves deployment admission and the selected paths unchanged.
Check the command, status label and mounts together when overriding a
shared Compose service. Adopting the host tools requires no change to
scientific packages or runtime settings.
