# Release v0.15.7

The acquisition archive adopts linux-idmap 0.3.5. A timed-out identity-probe create can finish after the client has retired. The shared probe owner now reconciles the original token within its existing cleanup deadline, then applies the same full specification, engine-identity and retirement checks. It never replays creation or treats an empty inventory as confirmed retirement.

This corrects host acquisition and deployment preflights for every provider using the released archive. It adds no provider-specific recovery path, new timeout setting or lifecycle manager. Provider runtime modules, scientific dependencies, source permissions and credentials are unchanged; this correction requires host archive adoption, not replacement of otherwise qualified running provider images.

The Linux-IDMap regressions cover a late candidate after an empty lookup, ambiguous candidates, a mismatched image and creation that remains unresolved. Release qualification and exact artifact receipts belong to the maintained publisher under `release-artifacts/v0.15.7`. Host source adoption and operational acceptance remain separate facts in [the common-floor checklist](141_common_provider_floor_checklist.md).
