# Release v0.15.5

The shared proxy requires an explicit `proxy.interface` setting. Its existing DNS and TCP owners bind to that interface, and an unavailable interface fails without falling back to system routing. A deployment may explicitly select `system` when normal host routing is its intended policy. Missing interface configuration is refused before replacement.

The outbound interface is a lifetime grant. Changing it requires the managed proxy restart; live reload refuses a route change before modifying the running policy or admission limits. The same single proxy continues to serve the configured API and model destinations, and its endpoint health checks use the actual route. No relay, host routing change or compatibility mode is added.

Set the host's interface in its operator-owned shared settings before upgrading. The ProArt CPU rollout selects WLAN `wlp10s0`; GPU scientific dependencies, GPU images and GPU services remain outside this release's rollout scope.
