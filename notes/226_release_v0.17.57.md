# provider-core 0.17.57

The host tools now inspect deployment images once for startup and provider
checks. During `qualify` and `up`, adapters can read `inputs/image-facts.json`
in `deployment_admit` and use `hub.deployment.configuration_probe` for
services that support `--check-config`.

Run `make hub/update VERSION=0.17.57` before adopting these adapter changes.
The runtime wheel can stay pinned. For online image acquisition, select a
named network device. Failed host updates now point to the retained logs.
