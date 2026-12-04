# SDK 0.15.9

Acquisition route selection now uses the existing shared operator menu. The SDK's separate hardware-description menu is removed; checker preparation, Docker acquisition and live provisioning use the same literal-or-number choices as other operator inputs. There is no implicit selection; `system` is available only as an explicit choice. A captured explicit value is reused by child owners; empty or unavailable explicit values refuse, ambient operator variables cannot select a route, and a device is checked again after interactive selection.

The chooser is shipped in the existing host archive's `tools/operator.sh`, so providers can delete copied inventory and admission logic while retaining their own Make-input provenance adapters. This changes host selection only: proxy DNS/TCP binding, acquisition worker grants, cancellation and retirement remain with their existing owners. The direct host HTTPS source updater still has no interface selection and is not covered by this correction.

The release follows the normal `publish/prepare` and `publish/release` workflow. Runtime `provider_core` implementation bytes remain identical to 0.15.8. Source adoption, contained caller regressions and any operational change require their own acceptance; publishing this host owner does not by itself change a running provider.
