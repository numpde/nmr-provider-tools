# Provider core 0.12.1

Acquisition through the `system` route now uses the resolver configured in `/etc/resolv.conf`, including a local system resolver. Previously the shared proxy preferred systemd's upstream resolver list and excluded loopback addresses. That bypassed the host resolver's routing decisions and could time out even when the configured system resolver answered successfully.

The acquisition owner captures this resolver selection once, and the proxy accepts that captured local address only for the `system` route. Named-interface routes retain non-loopback DNS and device-bound sockets. Query failures do not switch resolver sources; query deadlines and destination restrictions are unchanged.

This patch updates both the SDK proxy and its released acquisition-owner archive. Provider execution, scientific behavior, dependencies and source-cache policy are unchanged.
