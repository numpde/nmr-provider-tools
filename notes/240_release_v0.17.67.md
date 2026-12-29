# NMR provider host tools 0.17.67

Run `make hub/update VERSION=0.17.67 NETWORK_INTERFACE=<host-network-device>`
and commit the updated host pin and bootstrap. Existing SDK locks stay in
place. The runtime remains provider-core 0.17.66.

Qualification and activation check required bind sources on the deployment
host before starting probes. Activation retires the probes before changing
services so an interrupted stop or start can be retried safely.

If qualification was interrupted, check its operation log and retire any
remaining probes on the original engine. Run
`make operations/reconcile DOCKER_CONTEXT=<context> RUN=<dated .in-progress name>`
to close the unfinished record. The original outcome remains unknown.
Repeat qualification to verify the deployment.
