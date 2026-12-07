# SDK 0.17.6

One-off worker projection separates Swarm scheduling from actual container resource grants. Compose's placement metadata no longer rejects an otherwise valid CUDA worker. Device reservations still require explicit admission and retain their exact NVIDIA device IDs; unsupported resource limits remain refused.

Immutable image acquisition asks Podman whether the exact digest-pinned reference already exists before contacting its registry. Existing cached content still passes the same digest, configuration and platform checks. Only a missing image triggers a pull; lookup errors and incorrect cached identity remain failures without replacement or network fallback.

OS package acquisition delegates three bounded retries to APT's existing transport owner for both index updates and downloads. It retains the same proxy, repository verification, pinned package versions and publication boundary. No retry controller or alternative route is introduced.

Runtime SDK library logic, scientific dependencies and policies are unchanged.
