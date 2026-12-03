# Provider tools 0.15.0

The shared CONNECT proxy can carry both local API and external model traffic. One destination table owns the permitted authorities and their connection rules:

```toml
[proxy]
max_connections = 64
log_level = "INFO"
max_admission_delay_seconds = 7
admission_order = "ready"
health_timeout_seconds = 10
health_interval_seconds = 30

[proxy.destinations."nmr.localhost:10443"]
connect_address = "127.0.0.1"
ca_file = "/srv/nmr/trust/api-ca.pem"

[proxy.destinations."api.openai.com:443"]
```

Each key is an exact host and port. An explicit connection address is authoritative: a failed connection does not fall back to DNS. Destinations without an address use the system route and resolver. Unlisted authorities and plain HTTP requests are refused. The old shared `api_proxy` configuration is replaced by this `proxy` table; there is no alternate-schema lookup.

Clients keep their original destination names, TLS verification and credentials. The proxy admits CONNECT destinations and relays opaque bytes. It does not inspect inner HTTP paths, authenticate model requests or terminate client TLS. Every client granted the shared socket can request any configured destination; this includes the outbox. The proxy receives no signing or model keys.

The same module's `health` command checks every configured destination through the actual Unix listener, then completes certificate-verified TLS using the original hostname. It sends no HTTP request or credential. `ca_file` selects public trust material for this probe only; omission uses system trust. A missing or malformed configured CA is a failure, never a request to use another trust source. The deployment owner grants each public CA file read-only at its configured absolute path.

The command has one aggregate deadline. Failed checks retain their phase and exception type without copying arbitrary exception text; remaining destinations are checked while time remains. An unattempted destination after budget expiry is explicitly marked unchecked. Local process liveness is reported separately. Passing checks establish current CONNECT and TLS readiness, not application health, valid credentials or future availability.

Docker drives these checks at the configured interval. Its timeout includes time to report and close resources after the probe budget. Changing the interval or budget requires the maintained proxy replacement command so Docker and the admitted configuration remain aligned. Upstream failure marks readiness failed; it does not introduce a proxy restart loop or a global per-Job admission gate.

The deployment retains its existing project, Unix socket volume, UID and shared group contract. Explicit replacement verifies the incumbent's ownership before applying the new command, network and public CA grants. Ordinary reuse requires those grants and installed health timing to match. The server polls its directory-mounted configuration every five seconds. A valid destination edit applies to new tunnels after the next successful reload; existing tunnels retain their admitted route and lifetime. An invalid edit is reported while the last admitted policy remains active. Adding or changing a public CA bind, or replacing its host file atomically, requires managed proxy recreation.

The shared deployment consumes a qualified public runtime through regular acquisition. Provider cutovers replace private model-proxy bindings with the shared socket and remove the displaced services, socket volumes and egress networks after their clients retire. SECS and Peak can then remove direct provider egress. Scientific workers, credentials, model assets, outbox queue contents and existing outcome-retirement contracts retain their owners.

Release qualification and local cutover receipts are recorded separately. This network correction does not complete the broader error-propagation work in note 139 or qualify protected GPU and ProArt deployments.
