# SDK 0.17.18

Interface-bound DNS now retries an unanswered query once from a fresh UDP source port. This can recover from a filter on the exact original port; a range-based filter can still affect both attempts. The retry keeps the same resolver, interface, question and transaction identifier, and stays inside the original three-second DNS budget or the shorter caller deadline. The first socket remains open until the exchange ends so a late original reply can still succeed. Both sockets close on success or failure.

Real UDP regressions cover a dropped first query, two unanswered attempts under a short parent deadline, and a late reply to the original socket. The normative clock check verifies that retry setup and waiting share the existing deadline. The general firewall qualification helper separately checks established UDP replies, an allowed new datagram and a denied new datagram inside a disposable network namespace; it refuses to load rules in the host namespace.

Deploy the published SDK through the shared delivery release owner to update the deployed proxy. Provider containers do not need a scientific image rebuild for this proxy correction. Host tools can adopt the authenticated release with `make hub/update VERSION=0.17.18 NETWORK_INTERFACE=<local-device>` and `make hub/verify`. Diagnostics remains 0.1.3; scientific dependency versions are unchanged.
