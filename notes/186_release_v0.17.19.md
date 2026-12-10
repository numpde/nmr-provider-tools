# SDK 0.17.19

Runner session cleanup now attempts both the scientific and control socket closes even when either close fails. The existing failure collector preserves a lone original cause or groups independent causes, including cancellation, after both attempts. Cleanup errors remain visible to the enclosing owner; the change grants no new retirement or retry authority.

Process-host shutdown now names scientific cleanup and native retirement as separate private phases. The coordinator retains the original I/O joins, final receipt classification and channel closure. Scientific grace and the native aggregate allowance keep their existing deadlines. Deferred observation barriers are bound explicitly, lifecycle return types state their owned facts, and native-budget exhaustion retains its original observation timeout as the cause.

Native coverage checks real descriptor release and exact failure identity when either endpoint fails, both fail, or cancellation accompanies a close failure. Existing lifecycle checks cover cancellation, repeated retirement, retained failures and bounded native termination.

Adopt authenticated host tools with `make hub/update VERSION=0.17.19 NETWORK_INTERFACE=<local-device>` and `make hub/verify`. Runtime consumers adopt the issued SDK wheel and complete dependency selection through their existing package owners. Diagnostics remains 0.1.3; scientific dependency versions are unchanged.
