# provider-core 0.17.51

Update the runtime wheel for Job discovery and error reporting. After a
retryable list failure, the provider observes the shared delay and continues
with the next offering. A failing feed can no longer keep later offerings
from being polled. The provider reports recovery when the affected feed
succeeds. Shutdown can interrupt the wait.

The Hello publisher warns on the first retry and when the consecutive
failure count doubles. It logs the verified API receipt even when a
provider callback resets its retry delay. Retry permissions and delays
are unchanged.

If the interpretation service returns an unsupported assistant message,
the SDK rejects it before tool dispatch. When no endpoint succeeds, the
Job explains the service failure. Direct service advice appears once,
alongside any admitted input facts and the diagnostic reference. Operators
retain the underlying rejection.

The SDK redacts overlapping credentials together so replacing one cannot
expose part of another. For recognized credential fields, an unterminated
quoted value stays private through the end of the text. Job diagnostic
disclosure categories are unchanged.

When the shared proxy runs this wheel, successful health probes allow
the relay to finish TLS shutdown. A silent peer gets at most half the
remaining health budget, capped by `proxy.health_close_seconds` (0.25
by default). The handshake still determines readiness. Updating a
provider does not update the shared proxy.

Update the host tools for deployment and build recovery. A normal retry can
reconcile an interrupted build on the same engine and profile once the SDK
has recorded the admitted image and checked for active borrowers. The failed
record stays available. Other interruptions may still require explicit
reconciliation. Missing acquired images are reported before changing build
tags. Replacement builds keep the previous image reachable until retirement.

For root build contexts with a supported deny-all ignore file, the SDK tracks
the selected inputs. Qualify a new build record if the inventory changes on
upgrade. Subsequent edits outside that selection can reuse the image. Test
commands now resolve the selected suite without requiring unrelated inputs.
The rootless repository checker can read public source snapshots even when
the original files have owner-only permissions.

Services that disable swap receive the corresponding systemd scope property.
The first deployment can recreate those containers so the setting survives
manager reloads. The SDK also releases redundant host-tool copies after
successful maintenance while retaining operation results and failure evidence.
