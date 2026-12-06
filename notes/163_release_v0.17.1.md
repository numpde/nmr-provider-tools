# SDK 0.17.1

The cold Make bridge passes the checkout and complete recipe to the existing leased execution owner as separate arguments. Multiline recipes, `.ONESHELL`, parse-time `$(shell ...)` calls and source on `noexec` mounts now follow the same path. The existing installation regression exercises these actual GNU Make forms while preserving pin-change refusal, inherited leases and cold help.

Retention no longer rejects a run completed after its cleanup cutoff. Such a run has negative age and remains retained, including during concurrent completion or a clock adjustment. The existing expiry test covers that ordering while checking that eligible old payloads still expire. Required records, dependencies and unfinished work remain protected.

The retired bootstrap-only assembly path is removed, and bootstrap replacement directly exposes its atomic exchange before cleanup. An exchange error propagates naturally; a cleanup error still identifies that the new bootstrap was published. Runtime SDK library files and dependency intent are unchanged.
