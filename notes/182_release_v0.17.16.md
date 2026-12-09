# SDK 0.17.16

The released host bundle now includes both implementations required by `make operations/reconcile`: its shell launcher and host Python owner. Version 0.17.15 advertised the command but omitted these files from the payload, so reconciliation stopped before modifying an abandoned run.

The extracted-bundle qualification now executes the recovery command against a separate consumer checkout with a controlled external engine. It verifies the complete launcher/import path and preserves unknown original exit and effect outcomes. All shipped shell helpers receive syntax checks without a second hand-maintained file inventory.

This corrects host-tool packaging; provider runtime behavior and scientific dependencies are unchanged. Existing runtime installations may remain on SDK 0.17.15. Adopt the corrected host bundle with `make hub/update VERSION=0.17.16 NETWORK_INTERFACE=<local-device>` and `make hub/verify`.
