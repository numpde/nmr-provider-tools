# SDK 0.17.5

Acquisition scopes retain worker stdout, stderr and relay logs beside their explicit retirement receipt. Those logs survive private-client cleanup and publication of the enclosing operation. The enclosing run remains the only work-record publisher; a nested scope does not create a competing run or invent worker results in its parent's record.

Log capture failure does not interrupt physical container retirement. Once retirement is confirmed, the command reports the capture failure and keeps the available evidence. Unknown engine effects still withhold the retirement receipt and protect the inputs. Log budgets, private modes and engine log rotation remain unchanged.

Runtime SDK library logic and scientific policies are unchanged. Normal public acquisition and each provider's existing build and scientific lanes remain the path to deployment.

The complete installed Python image supplies the SDK's contained-execution marker. Production, test and scientific-check services inherit that image fact instead of repeating it in every Compose declaration.

Direct test workers inherit their rendered Compose command, including one decoding of Compose's dollar escaping. Explicit probe programs remain literal arguments. Current-image selection rejects a different hub release before reading its older captured build layout.
