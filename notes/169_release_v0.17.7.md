# SDK 0.17.7

Shared deployment distinguishes an acknowledged Docker stop from the provider's clean SDK exit. A later state-inspection or clean-exit refusal remains a failed deployment and still blocks worker replacement, but no longer records that completed stop as an unresolved mutation. Failed or unconfirmed stop clients remain protected.

Image construction retains Buildx's native state under the operation's private logs, outside every build context. After a joined unsuccessful Bake invocation, the owner can settle the mutation only when the exact new native group covers the captured target dependency graph and every matching engine reference has a terminal completion. This is limited to the observed single-node Docker driver, whose Moby exporter completes loading inside the solve. It preserves the original Bake status and never publishes a successful image from a failed invocation.

Missing, active, mismatched or unsuccessfully queried engine evidence leaves the operation unresolved. A valid JSON prefix from a failed history client is not completion proof. This release does not reconstruct older lost-owner operations or invent their original exit status. It adds no recovery ledger, background manager or alternate build path.

Runtime SDK code, scientific dependencies, numerical tolerances and model bytes are unchanged.
