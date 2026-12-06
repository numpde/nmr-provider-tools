# SDK 0.17.0

Shared host tools now install once per release archive digest in the invoking user's data directory. Each repository retains a three-field release pin and a generated cold bootstrap. Ordinary Make commands authenticate the pinned manifest and payload, acquire the installation's borrower lease and retain the exact dependency bytes with the operation before granting them to an engine. Runtime SDK and scientific dependencies are unchanged.

`hub/setup` downloads through the host's explicit network settings; `hub/import` admits an offline archive. Both preserve setup logs and outcomes, reuse an authenticated installation without networking, and refuse a damaged occupied release. Concurrent installers reuse the completed winner. Explicit removal refuses a live borrower. Bootstrap refresh derives its files from the authenticated release inventory under the checkout lease.

This replaces full checked-in host runtime trees and the old source-replacement commands. Consumers must adopt the cold Make entry point, the version/archive/manifest pin and explicit retained hub inputs together. There is no old-layout fallback. The focused installation, source, bundle, capture, deployment, publication and retention checks cover concurrent reuse, pin changes during Make, cancellation and truthful retained failure paths.
