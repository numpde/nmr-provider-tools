# SDK 0.17.15

Successful builds and tests release their private wheel, source, hub and scratch captures after workers retire. Current image selection keeps its compact manifests, hashes and image records; producer outputs remain protected by existing dependencies. Failed and unfinished work stays outside this early compaction, and interrupted cleanup can retry without another persistent marker.

Legacy build captures can also release their inputs after a complete engine inventory confirms their images absent and no unfinished or terminal run still depends on them. Requests, results and producer outputs remain retained.

Successful build, test and deployment mutations invoke the existing image-retirement owner after publishing their result and releasing their checkout lease. Daily cleanup can bind explicitly to a local engine with `make cleanup/timer/install DOCKER_CONTEXT=<context>`. Busy cleanup defers; maintenance failure cannot replace the primary operation result.

Image ownership remains recorded until a complete engine inventory confirms absence. Temporary resolver and test-environment images share that ownership path, including when a later phase fails. Retirement batches metadata queries and keeps current selections, unknown aliases and container borrowers protected.

`make operations/reconcile RUN=<dated .in-progress directory> DOCKER_CONTEXT=<context>` can close an abandoned build or deployment wrapper after current native clients, input borrowers and dependencies are checked. Its original exit status and effect outcome remain explicitly unknown. Partial output is preserved; reconciliation neither admits nor deletes images.

Explicit shared-proxy replacement accepts a changed executable layout after checking the incumbent service, socket, numeric identity and settings grant. Ordinary proxy reuse still requires the selected executable and fixed grants. For the older deployed layout, prepare the new image, restart the proxy, then bring up the outbox; the queue and socket volumes remain in place.

Ruffer owns portable lint. The duplicate repository scanners and their report machinery are retired; repository-specific source, engine, cleanup, release and example behavior checks remain. Release publication preserves authored notes without imposing a wrapping rule. Process-host, source-transfer and retained-execution failure contracts are now explicit in type annotations.

Adopt the authenticated host release with `make hub/update VERSION=0.17.15 NETWORK_INTERFACE=<local-device>` and `make hub/verify`. Runtime consumers adopt the separately published wheel and its exact dependency artifacts through their existing package owners.
