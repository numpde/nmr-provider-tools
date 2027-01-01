# NMR provider tools

The code here helps NMR providers talk to the API, deliver results and deploy. Each provider brings its own scientific code.

[Enroll a provider](examples/enrollment.txt) covers the first Job, a reproducible build and API registration.

Get `provider_core` and its lock file from [GitHub Releases](https://github.com/numpde/nmr-provider-tools/releases). The [package docs](packages/provider-core/README.md) explain how to use it.

The diagnostic runtime requires Python 3.14 and the exact `nmr-diagnostics`
dependency in its issued locks. The shared contract is published separately;
the [SDK documentation](packages/provider-core/README.md#diagnostics) explains
source-bound output and the current API limits.
Published delivery declarations below still select their existing releases;
candidate qualification does not update a running deployment.

Shared delivery stores results and retries sending them to the API. Start with the [example config](config/delivery.toml.example) and save the host's copy under `config/deployments/<name>/settings.toml`. Named deployment settings are local and ignored by Git. Providers use their own repository's deployment settings to identify the shared socket grants; they do not read this file. Keep the settings directory searchable by its group and the file readable by that group (for example, modes `0710` and `0640`). When replacing the file, preserve its group and group-read permission so live reload continues to work.

Prepare the checked-in delivery release in the shared wheelhouse, then start the
named deployment:

```sh
make delivery/prepare DOCKER_CONTEXT=science WHEELHOUSE=/path/to/wheelhouse NETWORK_INTERFACE=<wlan-interface>
make delivery/deployment/up DOCKER_CONTEXT=science DEPLOYMENT=localhost
```

On a new host, first run `make images/acquire DOCKER_CONTEXT=science
NETWORK_INTERFACE=<wlan-interface>` to acquire declared immutable images through
that interface into the selected Docker store. Preparation acquires and checks
the complete locked environment, then builds offline.
When selecting a delivery release, update `requirements/delivery-release.json`
with its issued wheel identity and first-party source identities. Run
`make packages/intent`, then resolve and review the complete delivery environment
with `make packages/stage PROFILE=delivery` and apply that exact reviewed stage
with `make packages/apply PROFILE=delivery STAGE=<run>`. Supply `DOCKER_CONTEXT`,
`WHEELHOUSE` and the selected acquisition interface to those package operations.
The generated project and `requirements/delivery.wheelhouse.lock` are the
declaration view and complete resolved selection; no component locks are merged.
Prepare the new release to build its
image. Starting the outbox retains its queue and leaves an
existing proxy running. `make delivery/deployment/proxy/restart DOCKER_CONTEXT=science DEPLOYMENT=localhost`
updates the proxy separately. Status, logs, and down use `PROJECT` from the
settings file so they remain available for recovery without a prepared image.

An existing proxy can serve the outbox when its local process is live and its
fixed grants match the selected deployment. A model endpoint outage does not
block outbox startup or repair. Creating or replacing the proxy still requires
all configured endpoint health checks to pass.

The acquisition owner also accepts an upstream `http://`, `socks5://` or
`socks5h://` URL through `acquisition_set_route`. The shared gateway owns that
connection; workers keep their isolated loopback HTTP proxy and cannot fall
back to direct egress. `socks5h` delegates destination DNS to the upstream proxy.
Proxy URLs require an explicit port and do not accept embedded credentials.
The bootstrap bundle includes the hash-pinned `python-socks` transport, so
consumer launchers need no installed SDK or SOCKS implementation on the host.

Acquisition captures DNS configuration once per operation. A named interface
uses its configured NetworkManager DNS first, then systemd-resolved link DNS;
if neither supplies usable IPv4 resolvers, it uses the host's configured global
resolvers. The `system` route uses global configuration directly. DNS queries
and destination connections remain bound to the selected route, with no
hard-coded public fallback. Configuration changes apply to the next operation.

The shared source bundle includes `packages/acquisition/acquisition_tool/dns.py` for host-owned build
launchers. Invoke it with `--interface <name> --output <private-scratch>/resolv.conf`,
then give that file to the proxy with `--resolver-file`. Keep it until the proxy
has retired. Containers receive the captured file, not host manager sockets or
tools. See [NetworkManager's device interface](https://networkmanager.dev/docs/api/latest/nmcli.html)
and [systemd-resolved's link DNS](https://www.freedesktop.org/software/systemd/man/latest/resolvectl.html).

Outbox byte limits count terminal request bodies, not all disk use. Allow space
for each retained handoff's encoded credential and CA (up to 16 KiB and 1 MiB
before encoding), plus SQLite database and journal overhead. Item limits bound
the number of retained handoffs. A healthy process alone does not prove every
provider is publishing; use the operator status and logs to inspect progress.
`make delivery/deployment/status DOCKER_CONTEXT=... PROJECT=...` shows a private, fresh aggregate
observation of pending and held work, oldest pending age, paused publishers,
and body and publication material sizes. Queue counts are sampled at most once
every five seconds; the output includes their age. Inspect available space on
the volume's host filesystem separately. An unavailable observation means
unknown, not an empty queue, and queue status does not prove API acceptance.

The shared proxy delays new connections as its forwarding slots fill: no
intentional delay through 50% occupancy, rising linearly to seven seconds at
100%. Change `proxy.max_admission_delay_seconds` in the same settings file
to adjust the maximum for new connections, from zero (no ramp) to 30 seconds.
Waiting is bounded and consumes the caller's existing timeout, so sustained
overload can still fail a connection.
`proxy.admission_order` selects `ready` (the default, start the oldest
connection whose delay has elapsed) or `fifo` (preserve arrival order, even
when an earlier connection's delay holds up others). Both settings reload live.

One shared proxy process and socket serve every authority in
`[proxy.destinations."authority:port"]`, including API and model services.
Set `proxy.interface` explicitly to the selected host interface. DNS and TCP
sockets bind to that interface; an absent or unusable interface fails without
falling back to the host's default route. The explicit value `system` permits
normal host routing. Changing the interface requires the managed proxy restart;
live reload retains the running route rather than moving traffic to another
interface. An optional
`connect_address` selects an address while preserving the authority for TLS;
`ca_file` selects an exact public CA file mounted read-only at the same absolute
path. Do not select keys or credentials. Replacing a CA file requires the
managed proxy restart command to refresh that individual file bind; it does
not require copying certificates or changing provider configuration.

The shared deployment lane captures host-configured IPv4 resolvers with the
existing acquisition DNS owner, preferring the selected interface's settings.
It supplies the capture as explicit Docker DNS configuration so a container's
loopback resolver stub cannot replace it. A managed proxy restart refreshes
that capture; ordinary outbox startup refuses a different resolver list.
Queue inspection and explicit discard remain available without DNS capture.

The proxy's Docker healthcheck checks every configured destination through its
actual Unix socket and verifies destination TLS within the single aggregate
`proxy.health_timeout_seconds` budget (ten seconds by default).
After verifying the peer, the probe allows up to `proxy.health_close_seconds`
(0.25 by default) for TLS shutdown, capped at half the remaining budget.
The peer can omit its shutdown acknowledgement without failing the check.
`proxy.health_interval_seconds` sets its schedule (thirty seconds by default).
Changing the health budget or schedule requires a managed proxy restart so the
Docker healthcheck matches the selected settings. A ready status requires all
destinations to pass. Process liveness remains a
separate observation; outbox health still describes local intake, not remote
API acceptance. The proxy reads the destination inventory from the same
settings file, so health has no separately maintained endpoint list.



## Installing shared host tools

`hub/release.json` pins the version, archive SHA-256 and manifest SHA-256.
Each checkout includes its installer in `hub/bootstrap`. Run it once per
digest. Omit `NETWORK_INTERFACE` to choose a device at the terminal.

```sh
make hub/setup NETWORK_INTERFACE=YOUR_INTERFACE
```

Setup authenticates the archive and installs it atomically. It verifies and
reuses matching installations offline. Use `make hub/verify` for a separate
offline audit. Setup freezes the pin before transfer, records the result and
needs neither Git nor `gh`.
Release assets use the byte ceiling and socket timeout in the versioned SDK
`defaults.toml` under `[acquisition]`. Streaming enforces the ceiling even when
the response omits its length. A declared HTTP body must arrive completely
before its bytes can supply a release selection.
Offline archives use the same ceiling. Source pins, manifests and selectors use
the metadata ceiling. Payload reads obey both the file ceiling and their declared sizes.
Archive expansion is bounded before parsing its entries. Reads remain bounded
if a file grows after its initial size check.
Use `make hub/import ARCHIVE=<path>` for the same admission from offline bytes.
Select a different public release with:

```sh
make hub/update VERSION=0.17.8 NETWORK_INTERFACE=<host-network-device>
```

The publisher's HTTPS release record supplies the exact archive and manifest
digests. The existing installer authenticates the complete source before the
update publishes `hub/release.json` and its generated bootstrap together by
exchanging the complete `hub/` directory. Review and
commit those generated source changes. The update checks for selector changes
before publication and serializes cooperating commands through the checkout
lease; avoid editing that selector while the update commits. Failed or canceled
acquisition keeps the previous selection. Ordinary setup
still uses the committed full pin and never resolves a newer version.
`make hub/bootstrap/update` uses the same publication owner to regenerate cold
files for the current pin. The previous complete tree stays under the dated
checkout run until ordinary retention removes it.
If finalization fails with an unfinished record after acquisition has retired,
the owner prints a `finish-update` command with the run and confirmed status.
Before selection, retrying that command keeps any interrupted staging tree
under the same run and rebuilds the pair from the verified installation offline.
After selection, it verifies the published pair and finishes the record without
exchanging the retained old tree again. A second finalizer for the same run
cannot mark the active update as failed.

Tool release selection has the same explicit boundary:

```sh
make packages/tool/update VERSION=0.3.3 NETWORK_INTERFACE=<host-network-device>
```

This verifies the publisher's `SHA256SUMS` against the downloaded standalone
Tool before generating `builds/wheelhouse-release.json`. It needs no image
profile, wheel cache or Docker engine.

With host tools built from this source, Python `packages/lock`,
`packages/stage`, `packages/prepare` and `packages/acquire` obtain the pinned
Wheelhouse executable when missing. On Hub 0.17.69, run `make packages/tool`
first. You can still use that command to fill the cache separately.
Offline checks and builds never download the tool.

Only a missing file permits a download. The worker writes to private scratch.
After it exits, the host verifies the bytes and publishes without overwriting
another writer's file. The pool must support hard links within one directory.
If the digest differs, inspect `logs/tool.log` in the operation record and
set the suspect file aside before retrying.

In noninteractive runs, omit `NETWORK_INTERFACE` for a cache-only
`packages/tool`, `packages/acquire-debian` or `packages/acquire`. Supply it
to allow downloads. An explicit interface is always checked. Interactive
runs still ask for the interface before taking the checkout lock.

The source bundle also owns the shared host workflow helpers, `hub/work.py`
and `tools/operator.sh`. They use the standard library and Bash without importing
the provider runtime, so updating this source pin does not require changing a
provider's runtime SDK or scientific Python environment. Normal Make commands
authenticate and lease the exact installed release. Operations retain its bytes
under `inputs/hub` before granting them to an engine; they never mount the live
host installation.

The host helper owns dated run records, selection from actual completed outputs,
checkout leases and bounded filesystem cleanup. The provider adapter owns its
scientific profiles, configuration and outputs. The original SDK or native
operation owner must establish settlement before the adapter publishes success
or failure. An unfinished run remains protected; neither an IID file nor its
absence proves the engine is finished.
Profile and wheel-cache suggestions come from successful retained requests.
Adapters record the actual cache path as `wheelhouse` in that request (the Bash
binding accepts `begin --wheelhouse PATH`). Merely typing a choice does not
create another history store, and proxy credentials are not persisted for menus.

Image retirement first takes the checkout image lease and calls
`require_settled_engine_runs` for its selected engine. Any unresolved operation
for that engine, or imported legacy work whose engine is unknown, prevents
automatic image cleanup. Existing deployment and container references still
govern which settled images may be removed. Historical output is not, by itself,
a permanent image pin. Cleanup never reaches another checkout, scientific model
storage or the external wheel cache.

After successful publication, cleanup releases disposable inputs when no recorded
dependency borrows them. Builds with incomplete selection evidence keep their
captures. Build selection facts remain, including the snapshot metadata needed
by SDK commands for prepared environments.

Successful deployments, inspections, package operations and image acquisitions
release their private copy of the host bundle once borrowers finish. Package
runs also release their private Wheelhouse executable. Failed or unfinished
runs of these operations keep their copies for diagnosis and recovery.

Image retirement and engine cache collection verify the leased host tools
and record the release pin before contacting the engine. The run keeps
the recorded pin and logs even after failure or interruption. It makes no
private source copy. To inspect the exact tools later, keep the pinned
installation or its release archive.

Scheduled BuildKit collection logs a skip in the user journal when the
selected engine socket is absent. A successful timer run alone does not
prove that Docker pruned anything. Manual collection requires the socket.
If cache collection or an offline `packages/check` is interrupted, check
the reported containers on the original engine. Once the clients and
workers have stopped, run
`make operations/reconcile DOCKER_CONTEXT=<context> RUN=<dated .in-progress name>`.
The context must still select the original socket path. Reconciliation
checks owners and borrowers, keeps the logs and leaves the original
outcome unknown. If another container appears or disappears during the
inspection, reconciliation takes one fresh inventory. A second change or
an incomplete inspection keeps the record open. Repeat `packages/check`
to verify the artifacts.

For builds using the repository root, the SDK records the Dockerfile and
its active ignore file. A Dockerfile-specific ignore file takes precedence.
If the first rule excludes everything (`*` or `**`) and every exception
has a simple literal top-level name, the snapshot includes those whole
top-level trees. BuildKit applies the remaining rules. Other patterns keep
the full snapshot. Named contexts, pinned Gitlinks and package inputs remain
independent. An ignored host release pin can then change without invalidating
the image. Run `make build PROFILE=<profile>` once if the previous record
used a different inventory.

For `x-build-inputs`, image selection compares the producer tree contents,
modes, link targets and build arguments with the recorded build inputs.
Only relative links resolving inside the borrowed directory are supported.
Keep completed outputs unchanged while a build uses them. Rebuild once
if the previous build borrowed directories without recording their hashes.

Each checkout and profile retains a private tag for each distinct build
image alongside its declared Compose tags. Bake never needs to move the last
private tag off an older image. Cache hits can reuse a redundant tag once
published ownership and the current Docker bindings agree. Unrecorded names
remain untouched. Distinct checkouts retain separate claims even when Docker
deduplicates their image IDs.
Builds record declared-output digest aliases observed after the build that were
absent from its pre-build inventory, alongside their exact image IDs and declared
tags. Cache hits preserve earlier ownership without claiming preexisting aliases.
If publication stops after image admission, retry the same build on the same
engine. Under the checkout writer lease, the SDK checks for live borrowers
before closing the old run as failed. Its admitted image remains eligible for
cleanup. Only a successfully published build can become the current selection.
If admission itself is uncertain, preserve the run and check the engine before
using `make operations/reconcile RUN=<dated .in-progress name>`.
Retirement preserves current selections, container borrowers and unknown
references, including digest aliases in legacy records. It can release its own
retention references while another producer keeps the shared image. An unknown
reference within the same repository blocks that whole repository, because
Docker can remove digest references alongside a tag. Shared public Compose
names stay protected while foreign references remain. Complete ID absence alone
marks an image retired. Individual reference removal uses owned immutable digest
names and private retention tags. Public mutable tags are removed only through
the inspected image ID. Retirement rechecks that ID after releasing private
references so a remaining single public tag needs no second cleanup run.
Multiple remaining public tags keep an image retained. Removal never uses force.
Other users of the same Docker
daemon can race reinspection and removal, including rebinding a mutable name.


## Preparing and publishing a provider-core release

Release publication builds and qualifies new artifacts, then publishes them to
GitHub using Git and `gh`. Its approval, draft verification and publication
workflow is separate from downloading an existing bootstrap source release.

`publish/prepare` writes a reviewed, versioned release bundle into an explicit
`OUTPUT` directory; `WHEELHOUSE` is the separate shared dependency cache.
The default distribution is provider-core. The dependency-free contract uses
`PACKAGE=nmr-diagnostics TAG=nmr-diagnostics-vX.Y.Z` with the same preparation,
verified publication and package-specific index update.
Create a new, empty, caller-owned mode-`0700` directory before invoking:

```sh
mkdir -m 700 -- release-artifacts/v0.6.8
make publish/prepare TAG=v0.6.8 DOCKER_CONTEXT=science \
  WHEELHOUSE=/actual/shared/cache \
  OUTPUT="$PWD/release-artifacts/v0.6.8"
```

The output contains `artifacts/` (the qualified release inputs),
`release-build.log`, `release-test.log`, and `release-notes.md`. Inspect
them before publishing with
`make publish/release TAG=v0.6.8 ARTIFACTS="$PWD/release-artifacts/v0.6.8"`.
`ARTIFACTS` must point to the whole prepared directory. Keep it private
between review and publication. Before contacting GitHub, the publisher
copies the reviewed files into the operation record and checks their hashes
against the qualification log, manifest and release record. It also checks
the committed revision and release notes. These checks detect mixed or
stale files. They rely on the operator to protect the bundle and its logs
from coordinated edits. Preparation never publishes. Both phases preserve
previous release evidence.

Rerunning publication with the same committed source and qualified `ARTIFACTS`
can resume a matching unpublished draft. The publisher checks its title, notes
and existing asset bytes, uploads only missing assets, then verifies the complete
draft and publishes it. If publication succeeded but its acknowledgement or
local listing update was lost, the same command verifies the public release's
source tag, metadata and complete asset bytes without remote writes. In the SDK,
it also repairs the generated listing. A mismatch stops for inspection; existing
assets are never replaced.

GitHub release admission has one authored implementation in
`numpde/container-tools:tools/github_release.py`. Before publication writes,
the SDK publisher fetches the immutable commit in
`operations/release/github_release.source` and checks its SHA-256 before
executing the captured file. Fetch or digest failure stops publication; there
is no fallback implementation. The source pin and exact bytes are retained
with the publication inputs. This adds a GitHub source read to each publication.

When adopting a reviewed foundation change, update that commit/digest pin and
`tests/fixtures/github_release.response` together. The fixture is the frozen raw
API response, not another implementation to edit. The native publisher tests
execute its admitted bytes and reject unavailable, corrupt, empty, truncated or
JSON-wrapped responses before policy execution or release writes. Run
`make tests/repository DOCKER_CONTEXT=<context> TEST_PATTERN=test_publish.py`.

For a host-only change, leave the SDK version unchanged and use the next
release tag with the same `publish/prepare` and `publish/release` commands.
Preparation rebuilds the wheel offline and requires its bytes and metadata
to match the committed package listing. It then rebuilds and checks the
host archive independently. Only the archive, release record, checksums
and logs are published. The SDK listing stays unchanged.

When the runtime SDK changes, update its project version to match the
new tag. This also applies to changes in the wheel's packaged metadata.
The full release includes the wheel's exact `.metadata` sidecar and a generated
`provider_core-VERSION-simple.html` listing with wheel and metadata hashes.
After verified publication, the publisher copies that listing into
`simple/provider-core.html`. Commit and push this generated file as a separate
commit after publication. Consumers can give pip or uv the commit-pinned
listing as a `--find-links` URL:
`https://raw.githubusercontent.com/numpde/nmr-provider-tools/<commit>/simple/provider-core.html`.

Replace `<commit>` with the listing commit. The page describes that one SDK
release, and the sidecar stays beside its wheel in GitHub Releases. Publishing
the next release replaces the working-tree listing; consumers retain their
previous selection until they update their pinned page URL and SDK version.

Publication reports the `hub/update VERSION=...` command. The updater derives
the pin directly from the published release record, without another seed file.
Adopt a host release when the checkout needs a fix or capability. Group
compatible updates and prioritize security and recovery fixes. Changing the
host pin can change build recipes. It does not require updating the runtime
SDK or refreshing environment locks. Check in the generated bootstrap with
the pin so a fresh checkout and an existing installation use the same commands.

SDK unit tests run by module with four workers by default on
`tests/unit/provider-core`, `tests/package`, or `publish/prepare`.
Set `TEST_WORKERS=1` through `4` explicitly to change that allocation;
serial execution prints a warning. Test containers receive one CPU per worker.
This ports hello-world's module-level process isolation while retaining this
SDK's installed-package and asyncio-error checks in every worker. Module fixtures
stay together; complete module logs and timings are reported on completion.
Modules have no automatic deadline; cancellation joins their child processes.
Contract, integration and native suites remain serial. No additional test
dependency or image is required.

Normal installed SDK tests and repository checks print their dated `tmp/*_test`
record on stderr. Live stdout and stderr remain separate. Before removing the
exact workers, the operation collects their engine logs into private
`logs/worker-N/stdout.log` and `logs/worker-N/stderr.log`; no caller redirection
is needed. A lane records up to 64 sequential workers and stops at its first
failure, even when a caller handles the failing command's status.
Engine logs rotate at 8 MiB with one retained file, so older output may be
omitted. Each collected file has a 16 MiB write limit, with at most 32 MiB across
the lane. `result.json` records ordered worker IDs, observed container exits,
client and capture statuses separately; `logs_collected` confirms retrieval,
not a complete transcript. A capture failure fails an otherwise successful lane
without replacing an existing failure. Unconfirmed cleanup keeps the run
`.in-progress`; confirmed failures publish `.failed`. The shared run owner
applies its existing retention policy. Explicit HTML and release-artifact
destinations remain separate from these automatic logs.
Engine-side logs have their separate per-worker rotation limit and remain until
the operation retires its exact containers; the 32 MiB limit covers retained
host files rather than all Engine storage.
Interrupted workers retain the existing force-removal termination policy;
unflushed worker-side buffers may be lost.

Installed SDK test failures end with a **TEST FAILURE SUMMARY** listing
test and subtest names, source locations and short causes. Serial and parallel
runs include nested exception types even when the SDK suppresses a private
traceback. The full log above the index includes the unittest traceback and
selected facts such as the network stage, certificate verification code and
cleanup failure types. The isolated acquisition fixture sends these facts
before it exits and reports final success only after cleanup.

An unowned asyncio ERROR (including SSL handshake
resets and task errors) is a failing test and appears in the same index, even
when emitted during loop shutdown. Expected injected asyncio errors must be
explicitly captured and asserted within their test (for example with
`assertLogs("asyncio", level="ERROR")`); no exception type is globally exempt. A failed `publish/prepare` prints the summary
immediately and leaves `release-failures.txt` and the complete
`release-test.log` or `release-build.log` in the selected OUTPUT directory.
Failed artifacts are not eligible for publication. See `make help` for all
targets and arguments.

Builds, tests and deployments use Docker on Linux/amd64.

In a provisioned provider checkout, select the same deployment and Docker
context throughout. With the deployment build command in the checkout's
generated bootstrap, the normal sequence is

```sh
make build DEPLOYMENT="$deployment" DOCKER_CONTEXT="$context" WHEELHOUSE="$pool"
make up DEPLOYMENT="$deployment" DOCKER_CONTEXT="$context"
make status DEPLOYMENT="$deployment" DOCKER_CONTEXT="$context"
```

Build reads the deployment's Compose services and the image declarations.
It builds each missing or outdated profile once, offline. A current image
must match the recorded inputs and still exist on that engine. Shared roles
reuse one build. Supply `WHEELHOUSE` only when a missing profile needs
packages. Acquisition stays explicit. For a single image, use `PROFILE`
instead of `DEPLOYMENT`.

Keep the checkout stable through the command. The deployment build holds
one exclusive checkout lease from selection through final inspection.
If another operation holds the lease, let it finish and retry. Each
successful profile keeps its own evidence and can be reused on retry.
Building never starts or drains services.

For a failed solve, read the operation's `logs/build.log`. When the host
can check Buildx history, `logs/build-reconciliation.log` records why
completion remains uncertain. Keep inputs until all dependent solves stop.

Provider checkouts use `make status DEPLOYMENT=<name> DOCKER_CONTEXT=<context>`
for a structured, read-only operational report. The shared owner joins exact
container images to the installed SDK version/content identity, fresh worker
readiness and configured provider API connectivity. A service declares its probe
as literal JSON in its `io.nmr-provider-tools.status` Compose label; the selected
container must carry that same declaration. Worker probes use the SDK's existing
PID/start-time and freshness checks. Provider probes make one authenticated
inventory GET through the configured route and retire that exchange; they do
not publish Hello, claim Jobs or initialize science.

When both host and runtime support it, the provider probe includes
`last_accepted_hello`. It gives the API's UTC acceptance time and the
number of offerings in the last receipt recorded locally. Zero means
withdrawal. A failed refresh or local write can leave an earlier
receipt visible. Check the time before
using the count. This history cannot establish current availability or
successful science.

Each provider container runs one aggregate publisher. Its private
`/tmp` holds one small receipt. The probe checks the provider reference,
PID and process start time. A missing or unverifiable receipt gives
`null`. Older SDKs omit the field. Recording problems are logged and do
not prevent withdrawal. Status sends no extra API request for this field.

The installed operational probe is available from provider-core 0.17.23. Older
or unrelated services without a declaration retain image/process observations
and explicitly unsupported readiness. Failed or unavailable declared checks
produce a degraded report and a nonzero exit status; raw configuration, API
bodies and arbitrary probe output never enter the public report. Their bounded
diagnostics stay with the operation record.

Run qualification on the deployment host. Required bind sources must
already exist there. The host checks these paths before launching probes.
If a qualification is interrupted, inspect the retained operation and its
Docker label on the same engine. After its probes retire, close the
unfinished record with
`make operations/reconcile DOCKER_CONTEXT=<context> RUN=<dated .in-progress name>`.
This preserves the original outcome as unknown. Repeat qualification to
establish readiness.

Run `make up` and check `make status`. Before changing services, `up` checks
configuration, filesystem grants and startup probes. The SDK and provider
share one inspection of each immutable image. For just those checks, use
`make qualify DEPLOYMENT=<name> DOCKER_CONTEXT=<context>`. It retains evidence
under `tmp/` and stops before service inventory or changes. Its offline probes
publish no Hello and run no Jobs. Model correctness and live API acceptance
require separate checks. `make config` only renders Compose.

If a probe fails, open the reported `logs/<probe>.stderr` in the final
operation directory. It includes Docker errors such as missing device grants.
These can occur before a container produces any `logs/worker-N/` output.
When a deployment command captures a Docker failure, it reports the exit
status and the corresponding log within that same operation directory.
Keep the inputs and logs private. For source capacity checks the host
records the request under `inputs/` and sends it to the isolated worker
on standard input. The request can contain provider configuration. Each
capacity image must declare a non-root numeric UID and GID. The host uses
the identity from that image's verified inspection.

For offline probes, adapters must explicitly set `include_devices=True`
to borrow a declared GPU or `readonly_mounts=False` to allow a declared
writable mount. Supply a list of individual GPU indices, GPU UUIDs or
MIG identifiers in `device_ids`. NVIDIA visibility modes `all`, `none`
and `void` do not identify a device. Explicit IPC modes must be `private`
or `none`. An explicit cgroup namespace must be `private`. Omitted modes
use engine defaults. The only supported `security_opt` is
`no-new-privileges`, either bare or explicitly true.

Keep each offline probe's stdout and stderr below 256 KiB apiece. At the
limit the host refuses admission because it cannot confirm complete output.
This capture budget is separate from the retained Docker worker logs.

To drain one provider, run `make down DEPLOYMENT=<name> DOCKER_CONTEXT=<context>`
in its checkout. A replacement through `make up` drains it automatically.
With separate admission and execution events, SIGTERM stops new claims and
lets admitted jobs finish and hand off results. The host waits for a clean
provider exit before stopping workers. Unsettled work can keep it waiting.

If a retained build is missing or out of date, `qualify` and `up` list the
affected services and the first failed input checks for each unmatched
profile. The operation keeps this report in `logs/image-selection.log`.
Repeat the deployment build above, then retry the original command.
Older bootstraps require one `make build PROFILE=<profile>` per miss.
A matching record still needs engine inspection and startup checks.
Unreadable inputs or corrupt evidence stop selection immediately. If the
selector reports a SHA-256 mismatch, preserve the named file and the
same build's `inputs/request.json` together for diagnosis.

If a project includes an undeclared service, both `up` and `down` stop
before draining the provider. Use `make status` to identify the container
and resolve its ownership. Keep automatic restart in the production overlay
so development containers stay down when the engine starts.

`make up` leaves healthy services running when membership, images, declarations
and startup files match. It checks declared healthchecks. `make status` checks
API connectivity and worker readiness separately, so a transient remote
outage alone cannot trigger a deployment restart.

Commit public deployment settings before `make qualify` or `make up`.
Both commands probe private copies of checkout-backed Compose configs and
the provider configuration directory. Keep credentials and local CA files
in separate grants. The provider status label and the launcher's `--config`
or `run` argument must select the same file. A mismatch, uncommitted settings
or extra files in the configuration directory stop admission before any
service is drained.

Only `up` publishes new settings, after checking the probes and current
services and before draining the provider. If probe cleanup is uncertain,
keep the reported workspace for recovery. Once activated, settings survive
checkout changes and container restarts. To roll back, restore the previous
settings in Git and repeat `make up`. A provider-only change keeps unrelated
worker mounts stable. Upgrading from a combined snapshot can replace affected
services once as their mount paths change. After a partial Compose failure,
inspect `make status` before retrying or restoring the previous revision.

The operator's store at `${XDG_DATA_HOME:-$HOME/.local/share}/hub/configurations/`
retains one copy per distinct generation of each mounted file or directory,
including generations published before a later Compose failure. There is no
automatic expiry. Other checkouts and stopped containers may still use them.

If admission reports damaged settings, pause deployments sharing the store.
Check mounts of running and stopped containers on every engine using it.
Drain affected deployments with `make down`. Once nothing references that
generation, move only its named directory aside for diagnosis. Run
`make qualify` to check Git settings, then `make up` to recreate the
generation and `make status` to verify the deployment.

Startup identities run offline under the service's ordinary UID and file grants;
they retain hashes, never credential contents. The configuration snapshot owns
its backend revision. Unsupported fingerprint grants disable the shortcut and
leave ordinary deployment behavior available. Mutable scientific volumes keep
their existing model-update owners; deployment convergence does not claim their
contents were reloaded. Local file generations accompany content hashes, so
settled replacements and edits restoring old bytes remain visible on the next
up. Like the container snapshot, this is a point-in-time observation; an edit
after sampling may require another ordinary up, without a separate repair flow.

A retry also asks the existing recovery owner to close older unfinished wrappers
for the same deployment and engine. It requires complete current container and
native-client evidence and refuses active input borrowers. Closing a wrapper
preserves its original exit status and effect outcome as unknown; observed
current convergence never fabricates an earlier acknowledgement. A cleanly
stopped provider resumes without a second stop command.

If the provider exited with code 1 and Docker reports no OOM kill, an
explicit `make up` can restart that exact container when all deployment
inputs still match and its dependencies are running. Where a health check
is declared, startup waits up to 150 seconds for it to pass. The command
verifies the same container after startup. Docker may independently
restart a process after a nonzero exit,
including an OOM kill, according to its configured policy.

The SDK checks each reusable service's `restart` setting before applying changes
and reads it back after Compose finishes. `make status` reports a mismatch
or a failed health check even when the application probe succeeds.
Compose translates `deploy.restart_policy` independently. Services with that
setting skip the SDK shortcut and the direct restart-policy comparison.
Restore a changed policy on an otherwise matching service before retrying.
An active Docker restart or pause blocks `up` before any service is stopped.
Use `make status` to inspect the result and `make logs` for failure details.

Host commands require Bash, Python, GNU coreutils and util-linux `flock`.
Minimal checker images need those utilities too: BusyBox `timeout` lacks the
foreground deadline policy, and BusyBox `flock` lacks the shared lease's wait
options. Declare the utilities in the image's existing package intent.

Run the reproducible failure-sequence corpus against the installed package with
`make tests/fuzz/provider-core DOCKER_CONTEXT=science WHEELHOUSE=/path/to/wheelhouse`.
It covers local TLS stalls, cooperative and blocked cleanup, interpreter retries
and handoffs, and durable outbox replay/restart histories. Failures identify their
seed and scenario. These cases also run in the ordinary unit/integration suites;
they use synthetic inputs and make no external model calls. See the
[resilience plan](notes/058_resilience_fault_sequence_tests.txt) for scope and limits.

Select a local Docker context for builds, tests and deployments with
`DOCKER_CONTEXT=<name>` on the Make command line, or choose one interactively.
There is no default. Contexts must use a Unix socket on the machine running
the command. Run operations on the target machine so bind mounts and network
interfaces refer to that host.

## Authored execution boundaries

### Who does what, and when

The hub cutover has this intended division of responsibility. Its implementation and
adoption are tracked in the [cutover checklist](notes/157_uniform_infrastructure_grand_plan.txt).

| When | Who | Responsibility |
|---|---|---|
| Shared release | SDK maintainer | Qualifies and publishes the shared tools, their generated bootstrap and release hashes. Maintains the common algorithms and tests. |
| Creating a provider repository | Provider maintainer | Adds the release-generated bootstrap and pin, the application and scientific code, dependency requirements and deployment configuration. |
| Before publishing the provider | Provider maintainer | Generates and commits exact dependency locks through Wheelhouse, then qualifies the provider's actual behavior. |
| First installation on a host | Host operator | Clones the repository, supplies that host's network settings, Docker context, wheel cache and deployment choices, and runs setup when the pinned tools are absent. |
| During setup | Bootstrap code | Downloads using that host's network settings, checks the archive and manifest hashes, and atomically installs the tools. Verifies and reuses an existing matching installation. Retains the setup result and logs. |
| Preparing execution | Host operator | Runs ordinary acquisition and build commands using the committed locks. |
| During those commands | Shared tools | Own leases, captured inputs, transfers, workers, logs, outcomes and cleanup. Provider recipes supply scientific decisions and required resources. |
| Qualifying a deployment | Provider maintainer or host operator | Runs `make qualify` on the actual deployment inputs, then the applicable scientific checks, including real GPU science for GPU roles. Public acquisition and a successful build alone are insufficient. |
| Starting the service | Host operator | Runs the ordinary deployment command for that host. |
| During startup | Shared deployment code and provider application | The deployment code selects successful images matching current declared inputs, checks configuration on those exact IDs, and starts the same IDs. The application initializes and registers its availability with the API. |
| Accepting the rollout | Host operator | Checks normal status and logs, then confirms fresh API acceptance after provider startup. A running process alone does not prove registration or scientific correctness. |

For a shared correction, the SDK maintainer publishes a release. The provider
maintainer or release coordinator updates the applicable repositories' pins and
qualifies adoption. The host operator pulls those commits, acquires missing
artifacts, builds and runs the ordinary rollout. Setup does not change pins or
dependency locks; those are reviewed repository changes.

### Source ownership

`host/tools/` contains the Bash orchestrators. `host/hub/` contains the Python
helpers they invoke on the operator's host, under the common `hub` package.
`packages/acquisition/acquisition_tool/` owns the authored acquisition
owner and resolver/identity sources. Host Python does not depend on the
container-only `tools` package.

The shared host code owns Docker selection, client setup, capture, execution, image
lifecycle and retained outcomes for every caller. `operations/docker/` retains
only the engine-cache maintenance policy and its shared-owner entrypoint.

`operations/checker/` prepares the checker image from its Dockerfile and
declared dependencies. The repository test launcher and the live checker
provisioning check live alongside their suites in `tests/repository/`.

`operations/delivery/` builds the shared delivery image and manages its
deployment. Its `image/` directory contains the Dockerfile, the deployment
entry point installed in the image and the runtime check used during its build.

`compose/images.yaml` declares the SDK's build, runtime, qualification, checker
and delivery environments. Package metadata remains the dependency authority;
`make packages/intent` derives the corresponding project views. The public
Wheelhouse Tool resolves, acquires and checks one complete `*.wheelhouse.lock`
per environment. Bootstrap dependency intent and exact first-party artifacts
live in `requirements/acquisition-bootstrap.pyproject.toml`.

For a selected role, refresh its intent, resolve a reviewable selection, apply
that selection, acquire its wheels and build the immutable environment:

```sh
make packages/intent
make packages/stage PROFILE=<role> DOCKER_CONTEXT=science \
  WHEELHOUSE=/path/to/wheelhouse NETWORK_INTERFACE=<wlan-interface>
make packages/apply PROFILE=<role> DOCKER_CONTEXT=science
make packages/acquire PROFILE=<role> DOCKER_CONTEXT=science \
  WHEELHOUSE=/path/to/wheelhouse NETWORK_INTERFACE=<wlan-interface>
make build PROFILE=<role> DOCKER_CONTEXT=science WHEELHOUSE=/path/to/wheelhouse
```

Applying a stage uses its exact retained lock and current dependency intent. It
does not need a wheel pool, acquired images or a resolver. Compatible stages can
be shared by build-profile aliases of the same complete environment on the same
engine. Byte-identical pending locks share one choice, using the newest stage.
With distinct pending locks, select `STAGE` explicitly or choose from the terminal
menu. Explicit `STAGE` can still select an older equivalent run for provenance.
Reapplying an already selected lock does not rewrite the file. When retention
expires a stage's inputs, its receipt remains visible for diagnosis and the
stage leaves the menu. Use a retained stage or run `make packages/stage` again.

Acquisition uses the Tool's verified artifact publication. Offline checks and
builds read the shared cache with networking disabled. Lock refresh is explicit;
acquisition and builds leave committed dependency intent unchanged. SDK artifact
recipes select the completed environment records and install only the candidate
wheel into a disposable layer; they never resolve another dependency graph.

The common image recipe installs platform wheels, Debian archives and then
portable wheels. The two Python contexts come from one checked lock. A final
dependency check covers the installed environment. Debian or portable updates
can reuse the native and CUDA installation layer.
`make tests/images/identity DOCKER_CONTEXT=<context>` checks this with small valid
wheel and Debian fixtures and real BuildKit cache observations. It requires committed,
unchanged candidate host sources and uses only the acquired Python base offline.
It also checks automatic reference release between two producers of identical
image bytes, with the other producer and public Compose names preserved.

Repository checks mount the shared captured checkout read-only. The capture
owner applies Git membership and private-path exclusions. The launcher removes
generated Git metadata before granting the capture. Native cache inspection
checks the live checkout before the worker starts. The trusted checkout launcher
and shared capture tools run on the host.

Pass `--policy ruffer.toml` when using the Ruffer controller against SDK files,
or use `make -f ../ruffer/Makefile rules/check POLICY=ruffer.toml` for discovery.
A completed format operation is separate from its reported code findings.

### Debian dependencies

Declare only direct packages in the profile’s `x-package` mapping. Profiles
can share the same OS lock when their base digest, architecture and package
requests match.

```yaml
os-packages:
  lock: ../containers/test/os-packages.lock
  packages: [git, make]
```

Supply the profile, engine and wheel pool as usual. To refresh Debian packages,
run `make packages/lock DEBIAN_SNAPSHOT=20261222T000000Z NETWORK_INTERFACE=system`
with the desired past UTC cutoff. This selects a separate transaction from
Python locking. To review first, use `packages/stage` and then `packages/apply`
with the same cutoff. Review and commit the generated OS lock. Repeating a
Python lock update leaves Debian dependencies alone.

APT runs inside the pinned base and authenticates Debian main, updates and
security snapshot indexes with its archive keyring. Only the historical
sources permit expired metadata. The reviewed lock selects the entire archive
set and its hashes. An older cutoff will continue to select older packages,
including older security revisions. Advance the cutoff to take fixes.

`make packages/acquire NETWORK_INTERFACE=system` obtains missing archives and
repairs corrupt entries. `packages/acquire-debian` verifies the complete
archive set again after a repair. `packages/check` and `build` work offline. Keep the
wheel pool, including its `debian` directory, to rebuild during archive outages.
An empty cache requires the selected snapshot service to remain available.

To prove recovery after a Debian lock change, run
`make packages/acquire-debian PROFILE=<role> WHEELHOUSE=<empty-directory> DOCKER_CONTEXT=<context> NETWORK_INTERFACE=system`.
This retrieves and verifies every locked Debian archive without fetching
Python wheels or writing to the normal cache. Use a new directory on each run.

To check every distinct Debian lock locally, use a provider or SDK checkout
with host tools 0.17.63 or later. Choose an existing local Docker context
and wheel pool. In a fresh checkout first run `make images/acquire
DOCKER_CONTEXT=<context> NETWORK_INTERFACE=<device>` to record the pinned
base images, even if Docker already has them. The example uses a context
named `generic` and sibling checkouts.

```sh
DOCKER_CONTEXT=generic NETWORK_INTERFACE=system WHEELHOUSE="$HOME/Downloads/wheelhouse" \
  python3 -I -S -B ../nmr-provider-tools/operations/debian/check.py --diff
```

`--diff` compares each lock against signed indexes at midnight UTC without
downloading the locked archives. It prints the changes and review directory
and exits nonzero on differences or errors. To test recovery instead, replace
`--diff` with `--replay-only`. Each distinct lock gets an empty temporary pool
and needs no `WHEELHOUSE`. Neither command writes tracked locks or requires
a desktop, timer or GitHub runner.

The optional weekly desktop check uses the same comparisons and sends
notifications for updates. Use host tools 0.17.63 or later in each checkout.
On success, `make --no-print-directory packages/stage` prints the completed
stage directory on stdout. Progress stays on stderr. Always check the exit status.

Link the user units from the provider tools checkout. The defaults
use sibling checkouts under `~/repos`, the `science` Docker context, the system
network route, `~/Downloads/wheelhouse` and `notify-send`. Override the working
directory or environment with `systemctl --user edit provider-debian@NAME.service`
if your sibling checkouts, Docker context or cache live elsewhere.

```sh
systemctl --user link "$PWD/operations/debian/provider-debian@.service" "$PWD/operations/debian/provider-debian@.timer"
systemctl --user enable --now provider-debian@{magnet-deploy,nmrpeak-repro,nmrnet-repro,nmr-provider-tools}.timer
journalctl --user -u provider-debian@magnet-deploy.service
```

On Mondays between 09:00 and 09:10 local time, each checkout checks for
updates first, then tests recovery separately for each distinct Debian lock.
Missed runs catch up when the user manager starts. Each failed operation
gets one retry after a minute. An
unavailable archive cannot suppress an update notice. The checker verifies the retained
lock digests and journals each update before attempting its desktop notification.
A failed notification leaves other checks running and marks the service failed.
The journal identifies the stages to review. A date change
alone stays quiet. The check leaves tracked locks and running images unchanged.
It covers the declared Debian packages and their resolved dependencies. Base
image and Python dependency updates require separate review.
Disable a checkout before moving or deleting it with
`systemctl --user disable --now provider-debian@NAME.timer`.

Private diagnostics candidates use the same commands with an explicitly selected
private `WHEELHOUSE`, containing the exact locked public wheels and the issued
diagnostics wheel. Keep candidate bytes out of the shared public cache. Lock
refresh accepts that read-only wheel directory through `WHEELHOUSE`; the lock
still records distribution names, versions and hashes, never local file URLs.
The current diagnostics candidate has no public acquisition origin, so these
private proofs do not authorize publication or make shared-cache acquisition
complete. Candidate unit builds accept alpha, beta and release-candidate
versions; stable release preparation continues to require `X.Y.Z`.

`packages/provider-core/sdk_build/` acquires SDK dependencies, builds distributions
and runs tests against the installed SDK. The container workers in
`tools/release/` qualify SDK and host artifacts. The host command in
`operations/release/publish.sh` prepares the selected release and owns remote
writes. Its sibling `capture.py` admits the reviewed bytes before publication.

`packages/type-requirements/src/type_requirements.py` owns the standard-library
type checks shared by the checker, installer, and SDK. The maintained build
targets include that source in each artifact, and SDK callers import it from
`provider_core.type_requirements`.

`tools/` contains shared Python modules for container operations.
`packages/provider-core/src/provider_core/bound_http_proxy.py` owns the acquisition
proxy source; the acquisition builder includes it from the candidate SDK wheel.
The installed `provider_core` package contains both portable scientific contracts and guarded operational
modules. `hub/bootstrap/` contains only the generated cold-start closure.
The complete authenticated host release stays outside the checkout, and each
operation retains its own admitted dependency before engine execution.

The native supervisor and Docker client are maintained and fault-tested in
`container-tools`. This checkout carries both scripts verbatim for offline use.
To adopt a tested commit, run
`bash operations/release/adopt-container-tools.sh ../container-tools COMMIT`.
It reads the committed blobs, protects local edits and writes
`requirements/container-tools.json` with the revision and both hashes.
Repeat the same command after interruption. The builder verifies the bytes
it packages. Run the repository checks and
commit the scripts and pin together so one revert rolls back adoption.
Providers receive changes through the ordinary host release and pin update.

Public Make targets remain the supported interface. The separation applies to
source ownership and execution policy, not to the names of published bundle
members or the operator CLI.
