# Shared provider infrastructure: complete cutover

2026-12-05. This plan supersedes adapter-by-adapter infrastructure repair as the
execution strategy for [the common-floor checklist](141_common_provider_floor_checklist.md).
The existing functional requirements and scientific exclusions remain in force.

The end-state is one released implementation of provider infrastructure, consumed
by all six repositories and their applicable maintainer-tool clients. Provider
repositories declare their products and science; they do not maintain competing
implementations of process, Engine, network,
build, test, deployment, logging or cleanup lifecycles.

Small private commits can make this work reviewable. They do not define separate
completion claims. The deliverable is the shared owner, all applicable consumers,
deletion of the displaced paths, and operational acceptance together.

The leaf-by-leaf target tree, source evidence and explicit merge/deletion
decisions are in [note 156](156_shared_file_tree.txt). Its necessity ledger
governs new shared files and surviving provider adapters.

## Grand plan: execution order and completion gates

This is the execution plan for the whole remaining goal, not just the host
extraction. Note 141 retains the detailed functional requirements and historical
receipts; this note owns the cutover sequence. The source census below is the
coverage map, not a new runtime profile registry.

The finished system must satisfy all of these statements:

1. A generic correction is implemented once at its shared owner and reaches
   every applicable consumer through a qualified release. Verified bootstrap
   snapshots are distribution of that owner; independently edited controllers
   are not.
2. Product repositories retain scientific decisions, dependency intent, role
   inputs, fixtures and literal commands. Adding an ordinary CPU role uses those
   existing declarations, without another profile inventory or copied lifecycle.
3. A fresh checkout can acquire its sources, tools, images and wheels through
   the selected WLAN route, then build and test offline in the selected Engine.
   Neither another checkout's cache nor its built images are prerequisites.
4. Normal lanes own bounded private evidence and cleanup. Known local refusal,
   settled failure, cancellation and unresolved effects remain distinguishable;
   terminal output cannot hang cleanup, cause replay or change settled work.
5. Real provider chains retain useful permitted type, step, input values and
   causes through correction, workers, batches, terminal delivery and logs.
   Refusal does not restart the provider or strand an Attempt. A following Job
   proceeds under the existing local durable-handoff contract; remote API
   acknowledgement is separately proved, not a new admission barrier.
6. Recording is one SDK/provider feature, initially enabled for all Jobs,
   protected for operators and entirely background-only. Its failure never
   blocks processing, holds an Attempt, changes an outcome or permits replay.
7. Equivalent authorized CPU configuration and operator paths converge; atomic
   configuration replacement reaches the next operation while active operations
   keep their snapshots. Protected GPU interfaces remain explicitly excluded.
8. Completion includes all consuming deletions, ordinary public acquisition,
   six local CPU acceptances and four authorized ProArt CPU acceptances. Source,
   contained qualification, built images and deployment are separate evidence.

### Work packages

These packages define ownership and dependencies. They are not permission to
ship a partial provider migration or to add a generic workflow interpreter.

| Package | Concrete deliverable and deletion boundary | Required proof before closure |
| --- | --- | --- |
| A — Settle the current candidate | Finish the exported operation owner's bounded reporting and SDK self-adoption. Preserve the primary result when final reporting fails, retain unknown retirement, and prevent subsequent automatic image effects on an unknown fact. | Real full unread stdout/stderr pipes; held cleanup and repeated signals; pre-dispatch failure; original status/result; no replay; no later retirement effect. Recorded and unrecorded callers need surviving diagnostic evidence; the remaining unrecorded edge closes with C. |
| B — Cold acquisition and package selection | Extend the existing route/acquisition owners for interface-bound sources, tool archives and immutable base/frontend images. Qualify Wheelhouse's group, issued-constraint, seed and selected-upgrade contracts on every actual in-scope dependency shape. | The checked-in bootstrap routes the first source update before an image exists; real Python 3.12 execution, bound DNS/TCP, redirects, exact digest/platform preservation in the selected Docker store and offline use. Real profile resolution/acquisition/check, unchanged scientific selections on initial migration, and invalid constraints/source evidence refuse at their owner. |
| C — Shared host transactions | Supply fixed package prepare/lock/acquire/check, image build, test, source capture, read-only operations and image retirement through existing SDK process/run owners. SDK lanes use the shipped implementations. | Actual Make entrypoints and child joins; ordered workers and bounded logs; offline builds; atomic output admission; known pre-effect failure versus unknown effects; protected borrowers and obsolete-image reclamation. Delete displaced SDK-private implementations too. |
| D — Runtime functionality and conformance | Close remaining composed diagnostic and reporting gaps at existing owners. Keep the shared contract and generic fixtures in SDK qualification; bind all six real Sessions/interpreters/tools through their maintained suites. There is no existing shipped test-support distribution to assume. | Real declared refusal, malformed correction, exhaustion, deadline, cancellation, uncertain native settlement and following Job; local durable ACK and remote terminal ACK separately; current-Job facts useful, foreign data/secrets excluded; actual advertised schema agrees with its validator. Preserve already-qualified scientific results. |
| E — Background recording | Implement the single SDK writer at the existing processing/conversation boundaries, with configuration, operator retrieval, bounded retention and explicit gaps. No API transcript store or assumed future consent API. | Off/on, queue pressure, slow/full/unavailable sink, cancellation and restart leave normal outcomes and progress unchanged; credentials excluded; operator access and missing/truncated records are honest. Separate recording from model-handoff history. |
| F — Complete consumer replacement | Prepare all six provider patches together, plus nmr-input and Wheelhouse maintainer-host adoption and the API's affected host compatibility refresh. Use normal candidate import, pure domain projections, canonical locks and authorized CPU config homes. | Every exposed lane/profile is accounted for; old controller/alias/loader deleted with its callers; no SDK-checkout dependency; exact real grants preserved. Keep scientific source recipes and independent package authorities; remove their generic transaction ownership. |
| G — Whole-candidate acceptance | Qualify the complete owner/tool/consumer set before SDK publication or provider activation. Audit authority absence and ordinary evolution, not just the latest slice. | All applicable real consumer suites, source/manifest closure, cold-route and cleanup proofs, no relevant regression or half-migration. One new ordinary CPU role and one shared policy correction require no mirrored controller edits. Baseline unrelated quality failures remain named, never counted as green. |
| H — Release, acquire and activate | Publish the dependency-ordered qualified artifacts, acquire exact public bytes normally everywhere, then activate FW six and ProArt four CPU graphs through maintained lanes. | Public/candidate identity, installed dependency and caller/worker pairing, actual image/grants/readiness, zero early restarts and post-start accepted Hello; preserved scientific assets, credentials, queues and non-target services. ProArt builds for itself through WLAN; no transferred bundles. |
| I — Final simplicity and completion audit | Remove rejected experiments, obsolete helpers/config paths and displaced tests; close normal recovery/retention and remaining unnecessary barriers at their owners. Reconcile note 141 against actual evidence. | Ordinary change, cold setup, interrupted recovery and cleanup need no ad hoc scripts, manual JSON, chmod or caller log redirection. Every applicable cell is proved; genuine protected/external blockers stay open rather than becoming a completion exception. |

Package D also closes the applicable uploaded-input ownership trace: SDK grants,
transfer and lifetime, nmr-input discovery/decoding, and local scientific
selection/conversion. Its shared-batch proof must state which captured policy
governs execution evidence and how each participant applies its own output
policy; combining participant permissions is not the default. Changed wire
representations require compatible API/delivery readers before producer
activation. Preserve the deployed receiver's wire contract by default and prove
it against that actual selected version. If a necessary correction cannot remain
backward compatible, its qualified API/delivery release and authorized deployment
must precede producer activation. A host-only API source refresh does not prove
running receiver compatibility and does not by itself require service activation.
Preserve the qualified fixes and scientific oracles already recorded
in note 141; a missing composition proof is not evidence that all those fixes
need rewriting. Use existing typed evidence and causal links, not another reason
taxonomy or permission registry.

Package B starts at the checked-in source updater, not at the first container.
The current `source_download.update()` calls `public_release.download_asset()`
through an ordinary urllib opener without route selection. Fix that existing
owner and prove the source-archive request, DNS, redirects and payload transfer
all use the selected interface. A routed later wheel/container fetch cannot
qualify this earlier cold-bootstrap gap.

Trace the first operation from an ordinary consuming Git checkout: its verified
checked-in bootstrap must already contain the route owner; select WLAN and
capture DNS, fetch and authenticate the pinned source under that owner's
route, join it, then atomically import the archive. The consuming Git commits distribute that bootstrap
before maintenance starts; an adjacent SDK checkout or a newly pulled image
cannot supply it. Prove the subsequent N-to-N+1 update as well as the legacy
importer's offline compatibility. Do not claim the old 0.15.9 downloader was
route-bound merely because its successor is. Route failure refuses before
transfer, with no default-interface retry.

The dependency order is **A → C** and **B → package/build parts of C**;
**D** and **E** can proceed at their existing runtime owners, with recording
capture hooks consuming the stabilized diagnostic/conversation contract from D.
Read-only consumer projections and regression design for **F** proceed in
parallel, then consume the frozen interfaces from **B/C/D/E**. **G** receives the
complete replacement set. **H** starts only after that acceptance; **I** audits
the resulting whole system. Recording must not delay an urgent functional
repair, but the full goal cannot be completed without its own evidence.

Keep source work and operational switching distinct. Do not publish an API just
to discover whether the other five consumers can use it. Candidate archives and
the ordinary explicit candidate importer support contained compatibility proof;
production uses only the subsequently published release and regular updater.
The prerequisite Wheelhouse algorithm release is independently qualified before
the SDK freeze, as ordered below. It is not an intermediate provider rollout.

### Release and rollout order

1. Qualify the exact built Wheelhouse runtime artifact, including its installed
   behavior and source rebuild, against the relevant real dependency shapes.
   Publish that independent tool artifact and verify its public readback. Its
   current source-test counts alone do not close this prerequisite.
2. Select those exact public tool bytes in the SDK host candidate. Before final
   qualification, choose an unused release version and freeze the clean source,
   artifact hashes, selected dependencies and complete consumer input sets. The
   private capability build from `5c7982c9` still labels its artifacts 0.15.10;
   that version is already public and must never be overwritten or republished.
   These private bytes are not the final release coordinate.
3. Qualify the frozen SDK artifacts and every complete consuming patch set
   through the normal contained candidate importer and maintained lanes.
   Consumer logic/deletion commits can already exist on the cutover branches;
   final public pin commits do not exist yet. Prove cold acquisition in an
   isolated relevant-cache/selected-store environment before publication. The
   real ProArt acquisition of public bytes belongs to step 6, after publication.
   Only after whole-candidate acceptance, publish the exact prepared SDK bytes
   through the maintained owner; do not substitute an unqualified rebuild.
   Verify public readback and commit the generated immutable package index.
4. Replace candidate imports with ordinary public acquisition, verify the
   manifest and commit the final public pins and consuming changes, including
   Wheelhouse's own maintainer-host change. This breaks the apparent release
   cycle: the tool algorithm release does not depend on its later host-only
   controller adoption. Host archives, runtime wheels, nmr-input and test support
   sources advance only where their actual contracts changed. Record the public
   index revision with the already-qualified artifact hashes; publication does
   not retroactively change the candidate's source or test inputs.
5. Verify all public-byte substitutions against the qualified candidate before
   the activation window. Re-run affected checks for material differences;
   identical runtime/scientific inputs do not justify another dependency or
   model cycle solely because a host-only artifact advanced. Prove compatibility
   with the deployed API/delivery versions; apply any required qualified receiver
   update under the existing API-update authority before changed producers.
6. Use one local mutation window at a time for the six FW CPU providers, then
   Mol, Magnet, Peak and Net on ProArt. After public readback, prove ProArt's
   actual clean-relevant-cache WLAN acquisition of sources, tools, base/frontend
   images, wheels and required assets, followed by offline builds and maintained
   up/down acceptance. It builds for itself; no FW artifact/image/cache bundle
   is transferred. Each graph records its own acceptance. No protected GPU
   activation, external model replay or new live test Job is part of this plan.

The cold-cache obligation covers disposable source/tool downloads, OCI
base/frontend images, wheels and declared build inputs. Durable model/checkpoint
and prepared scientific assets are not disposable caches: preserve their bytes,
locations and grants and admit them through their existing manifest/hash owners.
If a required asset is absent, its normal declared acquisition owner must fetch
and verify it over WLAN; do not borrow it from FW or manufacture a replacement.
Cold qualification never deletes durable assets to force a download. External
model replay means sending input to a hosted interpreter/model; public asset
download is a different operation and does not authorize such a replay. Existing
contained scientific checks run only where changed inputs require them.

### Parallel working contract

- The coordinator owns interfaces, tracked integration, adjudication, the
  dependency graph and the completion decision. Workers receive bounded,
  disjoint investigation, test or critique tasks in the same workspace.
- Route/package capability, host transactions, runtime conformance and recording
  are independent owner workstreams. Consumer pairs can prepare their domain
  projections concurrently after the shared contracts are explicit. Do not
  copy an incomplete controller into six repositories to create parallelism.
- Independent auditors review actual integrated bytes against the invariants;
  they do not inherit a requested conclusion. Separate test workers exercise
  normal lanes. Serialize only shared index/publication ownership, genuinely
  timing-sensitive/heavy tests and host mutations.
- Freeze each lane's relevant source/input set until it is terminal, then
  consume its actual result before changing those bytes. A changing-source run
  is diagnostic, not final acceptance. Re-run only affected boundaries after a
  correction; do not restart unrelated green suites or repeat unchanged model
  qualification to manufacture activity.
- Commit coherent audited source boundaries promptly. Keep temporary migration
  code private to the cutover branches and remove it before qualification;
  frequent commits are not separate releases or completion claims.

The bounded-reporting candidate now preserves settled work and refuses later
automatic image effects after reporting leaves retirement unconfirmed. Its 21
operation-log tests and 17 operation/identity tests pass in normal records
`tmp/20261205-091250-229266_test` and
`tmp/20261205-091328-317301_test`, including the final audit counterexamples.
The next implementation boundaries are selected-route downloader integration and
fixed package/build transactions with normal captured inputs, durable records
and output admission. Existing non-test
operations without a dated run also need that record ownership, including the
diagnostic-retention edge described below. The SDK branch remains unpublished.
Wheelhouse's `0c2c892` candidate is likewise unpublished. All consuming and
rollout packages remain open; this plan does not claim current live-state
verification.

## Review and current state

This is an as-of-`5c7982c9` source/evidence stocktake, not a fresh live-state
qualification. All six checked-in host pins remain 0.15.9. Public runtime
0.15.10 and the private cutover branch are different artifacts and evidence.

Implementation was paused for two independent review passes and a separate
coordinator source review. Pass one independently mapped host/package ownership
and runtime/functionality ownership. Two fresh workers made pass two over
evolution/simplicity and execution/failure boundaries without receiving pass
one's results. The refresh clarified the first source-download route, prerequisite
tool versus complete-SDK publication, candidate versus public consumer commits,
receiver compatibility and the distinct historical/current test records.
The coordinator checked the actual sources, duplicate hashes, package contracts,
deployment adapters, public configuration paths and archive construction.
These are source/design findings, not executed cutover qualification. Candidate
implementation evidence is recorded separately below.

The second plan review used two independent first-pass source readers, two
fresh second-pass reviewers and a coordinator pass. The synthesis removes the
assumed test-support distribution, orders real public ProArt acquisition after
publication, requires a fresh final release coordinate and makes deployed
receiver compatibility an activation gate. Durable assets are distinguished
from disposable acquisition caches. A proposed change
to the host-pin stocktake was rejected: direct inspection still finds 0.15.9
in all six `make/bootstrap/release.json` files; runtime 0.15.10 does not change
those host pins.

Already shared:

- All six repositories select host archive 0.15.9 with SHA-256
  `61aff2bb903b8741a754366ae2f0f4a6063540a79c17634476f19a333d0cf972`.
  Their verified bootstrap copies are distribution of one implementation.
- All six `make/deploy.sh` callers use the same released deployment owner.
  Checkout leasing, offline probes, cooperative retirement, Compose mutation,
  before/after project records and publication already belong there.
- SDK runtime owners already cover API clients, Attempts, execution and native
  calls, uploads/workspaces, interpreter composition and diagnostic projection.
- Wheelhouse owns package resolution and verified wheel selection; scientific
  libraries and model implementations remain separate product authorities.

Concrete incomplete adoption or missing shared capability:

- Chef/Mol `make/build.py` are byte-identical, 722 lines each. Their
  `make/runtime.py` are also byte-identical, 191 lines each. Their Python parents
  still launch Engine clients through ordinary `subprocess.run`.
- All six still have `make/runtime.py::Runtime.run`; config/status/log dispatch
  there remains generic even where up/down already delegates to the shared
  owner. Chef/Mol additionally own raw `check`/`isolated`/manual/model-test
  execution there. Replace those effect methods and their Make callers; retain
  pure Compose/domain projections such as `make/deployment.py`. Do not treat
  a filename's presence as proof that every function in it is generic.
- Magnet, Peak and SECS still have local `scripts/retire-images.py` policy.
  Mol/SECS `make/capacity.py` contains genuine application/staging projections
  alongside common request mechanics. Move the mechanics, not the product's
  capacity calculations, and account for every caller before deleting code.
- Other repositories implement their own package/build transactions and test
  controllers around common low-level primitives. Identical primitive versions
  do not establish common end-to-end ownership.
- At the initial census the SDK's test/log owner was private under
  `operations/docker`. The candidate now has one canonical
  [`host/tools/container_operation.sh`](../host/tools/container_operation.sh),
  included in the acquisition bundle's
  [`SOURCE_FILES`](../packages/acquisition/build/build_acquisition_bundle.py)
  with its client, context, lease, inspection and validation closure. The SDK
  uses that implementation too. Public release and all-consumer adoption remain
  open; the existing public archive does not yet supply it.
- Status/config/log commands, image-retirement policy, package/build capture,
  known pre-dispatch failure handling and test retention remain uneven.
- Public provider configuration is at `deployments/<name>/config/provider.toml`
  in some deployments and `deployments/<name>/provider.toml` in others. Container
  configuration paths also differ. These names have no scientific meaning.
- The SDK itself still documents checker base-image preparation as Docker
  default routing ([`operations/docker/docker.sh`](../operations/docker/docker.sh),
  `checks/base-image/download`).
  Its stdlib source updater has no interface selection. The WLAN/cold-bootstrap
  requirement therefore needs a correction at the common owner, beyond adding
  flags to individual providers.
- There is no shared durable background conversation recorder in the inspected
  SDK. This is a missing shared feature, not a reason for six provider writers.

Five local CPU providers have accepted the current diagnostic patch; Magnet
still runs its prior qualified version. All 17 current local provider/native
containers were running with zero restarts at the last recorded readback.
That operational patch acceptance does not close this infrastructure cutover.
Magnet's 11-path uncommitted lock/WLAN candidate is frozen and unqualified. Its
useful counterexamples may become shared regressions; its local controller
implementation has no presumption of surviving this redesign.

## Genuine differences and their owning declarations

| Product | Facts that remain local | What those facts do not justify |
| --- | --- | --- |
| Chef | Formula/peak input, model code and weights, ANTLR preparation, declared CPU and utility toolchains. No spectral-upload or source-capacity duty. | A second build controller, a no-source capacity probe, or a private test/cleanup implementation. |
| Mol | Uploaded-spectrum selection, calibration and window policy; installed application/reader capacity functions; scientific model and dependency declarations. | Reimplementing upload transport, capacity transport, package transactions or Engine lifetime. |
| SECS | Spectrum selection/processing, source-staging calculation, candidate/index assets and explicit mock-mode configuration. | Different network, capture, cancellation, logging or run-publication rules. |
| Magnet | Per-offering identities, model runners and native contracts, committed scientific/image inputs, provider product variants. | Separate provider/runner lifecycle machinery merely because package sets differ. |
| Peak | Typed/prose routing, multiplicity and scientific validators, HF/CHF checkpoints and role-specific read-only grants. Its benchmark is a separate scientific environment. | A private interpreter transport, a different test controller or dropping required checkpoint grants in a generic probe. |
| Net | Structure/spectrum input adapters, prediction/reader/SMILES roles, model identities, selected archive members and durable prepared scientific inputs. | A private generic test/build/acquisition dispatcher or different settlement semantics. |

Python versions, wheel ABIs, platforms, package sets, scientific tolerances,
checkpoint mounts and source-capacity duties are real inputs. Controller
language, resolver wrapper, flag spelling, primary lock format and configuration
directory history are not automatically justified differences. An alternative
format survives only when an actual artifact consumer requires it; otherwise
it is a projection of one authoritative selection.

Protected CUDA/GPU declarations, locks, assets and services stay untouched.
Generic infrastructure must preserve their existing declared interfaces without
claiming GPU scientific qualification. A shared replacement that cannot preserve
a protected interface is an explicit cutover blocker, not permission to change
CUDA incidentally or retain a second generic owner indefinitely.

## Finished ownership model

| Duty | Shared authority and final behavior | Provider contribution and deletion boundary |
| --- | --- | --- |
| Bootstrap and operator inputs | Existing SDK source updater, manifest verification, engine selection and route validation. One normal cold-start path, including WLAN-bound DNS/TCP and base-image acquisition. | Exact release pin and product/profile selection. Delete divergent input parsing, default-route aliases and handwritten helper forks. |
| Package prepare/lock/acquire/check | Wheelhouse owns resolution and wheel/hash semantics. SDK owns captured inputs, selected toolchain/image, isolated execution, output admission and atomic publication. Issued SDK installation locks remain owned release artifacts. | Existing package intent, scientific pins, sources and target ABI. Remove direct local UV orchestration and duplicated worker/receipt/cache transactions; derive any required pip requirements mechanically. Extend the package owner if a necessary current constraint cannot be represented. |
| Base images and offline builds | SDK owns acquisition of declared immutable image references, complete role build plans, selected wheel evidence, checkout lease, offline builder invocation, settlement and image publication/reuse. | Existing Dockerfile/Compose/Bake/input declarations and genuine materialization recipes. Delete duplicated transactions, whole-HEAD reuse guards, image identity algorithms and native-client controllers. Do not introduce a second handwritten profile registry or Dockerfile parser. |
| Test execution and logs | Promote the existing SDK operation owner into the shipped host closure and use it in the SDK itself and every provider. It owns exact worker identities, granted input snapshots, cancellation/join, bounded private stdout/stderr, live output, outcomes and retention. | Suite names, literal test commands, role images and required scientific fixtures/assets. Delete raw `run --rm`, local signal/wait loops, ad hoc capture scripts and per-repo log collectors. Operator tests must run without requiring the product lock they are intended to generate. |
| Deployment and read-only operations | Extend the existing shared deployment owner for config/status/logs. Keep its fixed up/down sequence and exact preflight grants; centralize remaining common capacity request mechanics there. | Pure Compose selection and scientific/image/contract admission. Remove generic parts of `make/runtime.py` and repeated probe/capacity transport, retaining application and reader calculations. |
| Runs, cleanup and recovery | Existing SDK run authority, completed-run sealing, artifact borrowing and one shared image-retirement policy. Protect live/container-referenced, selected build and genuinely unfinished work. Recover through the original effect owner using actual identity/settlement evidence. | Declarations of durable scientific assets and scientific equivalence. Add the missing Chef/Mol retirement callers and replace other copied retirement policy. No daemon-wide prune, permanent completed-run pins, timeout-based settlement or hand-edited recovery JSON. |
| Runtime error/reporting contracts | Existing SDK operation snapshots, typed causes, source ownership, batches, interpreter and terminal delivery owners. All six bindings use the same contracts. | Domain failure facts, real validators, allowed configuration policy and scientific results. Delete flattening/reclassification adapters and prove actual correction/terminal/next-Job behavior. |
| Background processing/conversation evidence | Missing shared SDK feature with the authorized contract described below. It is a separate feature deliverable, not an alternative local implementation of host infrastructure. | Provider configuration and operation identity only. No six transcript stores or assumed API storage/consent contract. |

The host distribution stays self-contained and usable offline after acquisition;
it must not require an adjacent SDK checkout or files borrowed from another
provider. Generic process/container ownership is implemented once in the SDK,
not copied there as a second version of each existing Python controller. Host
callbacks project data and domain admission. The shared owner controls effects
in the process that owns its cancellation and cleanup contract.
Retain the verified checked-in bootstrap closure so a normal Git checkout can
start maintenance without first downloading a Docker image or borrowing another
repository's tools. Source updates and base/frontend image acquisition must also
obey the selected route; they cannot be exceptions hidden below the common API.

SDK owner code and package-owned algorithms remain distinct: package metadata
resolution stays in Wheelhouse, scientific decoding in nmr-input, model-specific
transformation in the provider, and API/storage protocols in their existing
owners. A universal workflow interpreter, backend registry or duplicated profile
schema is not an acceptable replacement for the current duplication.

The concrete replacement set is:

- Keep and extend `host/tools/deployment.{sh,py}` and the existing acquisition,
  native, operator and run owners.
- Keep the canonical `host/tools/container_operation.sh` public and project-root
  aware; SDK-internal lanes delegate to it too. Its SDK adapter contains only
  the SDK's separate best-effort image-retirement policy, after shared cleanup
  and lease release. It is not a provider callback or a second cleanup owner.
- Supply fixed shared package, image-build and test operations in the host
  distribution. Each consumes the domain's existing declarations and literal
  plan; it does not interpret a provider-authored workflow language.
- Delete both copies of Chef/Mol `make/build.py` and `make/runtime.py` after
  moving genuine manual/scientific commands to pure local projections. Remove
  corresponding generic transactions from SECS's Make/tool callers, Magnet's
  lock/build/test scripts, Peak's lock/build/test scripts and Net's
  `tools/container.sh`/acquisition/build dispatchers.
- Replace copied image-retirement implementations with one shipped owner, add
  its absent Chef/Mol front doors, and retain only product asset/role facts.

A caller already using `inference_native`, `acquisition_scope` or `work.py` has
adopted that primitive. It has not thereby acquired a separate entitlement to
own the same generic transaction. Move that sequence once even when it is
currently correct. Conversely, do not delete an entire scientific tool merely
because its outer execution moves. The SDK owns common identity algorithms;
the product owns declarations of the inputs that contribute to its identities.

The common front doors use `DOCKER_CONTEXT`, `WHEELHOUSE`, `PROFILE`,
`DEPLOYMENT`, `NETWORK_INTERFACE`, `TEST` and `TEST_WORKERS` consistently where
applicable. An explicitly supported upstream-proxy transport belongs to the
shared route owner; a historical `PROXY_URL` spelling or `none` alias must not
silently choose a different route. Do not narrow a currently supported transport
without classifying its actual consumers and replacement in the coverage map.

## Source census and replacement map

The following is the two-pass source census, including utility and test roles.
It names public lane families and owning source boundaries; it is not a claim
that those lanes were executed. Each consuming change must account for the
concrete targets in its current Make/help surface. New aliases must not conceal
an old effect owner. No unlisted public lane is silently outside the cutover.

| Repository and current profile/role set | Public lane families covered | Replacement and retained domain boundary |
| --- | --- | --- |
| Chef: `provider`, `worker-cpu`, utility `weights-sanitize`; protected `worker-cuda` | `images/pull`; `wheelhouse/acquire`, `prepare`, `lock`, `acquire`, `build`; `test/operator`, `test/provider`, `test/unit` and their normative/adversarial branches; `test/model`; `up/down/config/status/logs`, `manual/config`, `manual`; `weights/download/verify/sanitize/watch`; `antlr/acquire/prepare`; `provider-tools/*`, `tmp/*`. | Delete generic `make/build.py` and `make/runtime.py`. Retain pure package/profile intent, manual-client/model-test arguments, sanitizer and ANTLR recipe. Strip Build/controller dependencies from `make/prepare_antlr.py` while preserving its exact captured inputs, worker sequence, selected prepared output and dependency edge. Add the absent image-retirement lane. |
| Mol: `provider`, `worker-cpu`, utility `weights-sanitize`; protected `worker-cuda` | Same package, base-image, operator/provider/unit/model test, deployment/manual, weights and maintenance families as Chef; no ANTLR family. | Delete the same two byte-identical generic classes. Preserve real InputReader/model/checkpoint gates and scientific test scheduling. Its existing combined worker/test API dependency is an explicit role requirement, not an excuse for another test controller. Add image retirement. |
| SECS: `provider`, `native`, `packages-cpu`; protected `packages-gpu` | `provider/wheelhouse`, `provider/native-wheelhouse`, `provider/image`; `packages/base-images/pull`, `packages/locks/write`, `packages/*/wheelhouse`, `packages/*/image`, `packages/images/retire`; `wheelhouse/tool/prepare/lock/acquire/check`; `test/input`, `test/provider/configuration`, `test/integration` including Bruker/JCAMP references, `test/deployment` including wheelhouse/release-asset/acquisition-network/e2e, provider/mock-runner e2e; checkpoint/manifest, MolFormer cache and candidate/qualification tools; maintenance. | Replace generic capture/worker/build/publication in `make/wheelhouse.mk`, `make/packages.mk`, `make/provider.mk`, `make/tests.mk` and `tools/wheelhouse.sh`; preserve `tools/wheelhouse_inputs.py`'s actual scientific/profile declarations and package selection. Keep source/index calculations, reference/e2e assertions, checkpoint conversion and cache contents. `interpreter/model-behavior` and GPU challenge/candidate lanes are source-classified only, with no authorized external-model execution. |
| Magnet: `provider-default`, `provider-proart`, `runner-e01-cpu`, `runner-e02-cpu`, `runner-g01-cpu`; separately protected CUDA lock targets | `build`; `provider/lock/write/check`, `runner/lock/write/check/upgrade`, wheel acquisition; `test/unit/contract/integration`, `check/test-image`, `test-image/base/build`; `up/down/config/status/logs`; explicit online `check-api`; image retirement and source maintenance. | Strip generic transaction ownership from `make/build.py`, `scripts/dependency-lock.sh`, `scripts/runner-lock.sh`, `scripts/test-base-build.sh` and Make test dispatch. Keep role/profile declarations in `make/image_profiles.py`, model contracts, committed input sets, installed-source and scientific tests. Preserve offline `validate-startup`; online `check-api` stays explicit. Replace the frozen local WLAN controller rather than completing it as an extra owner. |
| Peak: provider, HF/CHF CPU runners, test image; separate `benchmark-cu128` scientific environment | `runner/lock/stage/apply/check/compiler/check`, runner/provider wheelhouse acquisition; CPU role builds; `test-image/base/build`, `check/test-image`, test/unit/contract/integration/repository and focused suites; checkpoint import/recover and weights download/check; deployment/maintenance; benchmark build/lock/verify/devices/report families. | Strip generic worker, build, log and publication sequences from `scripts/runner-lock.sh`, `scripts/test-image-base.sh`, `scripts/container-test.sh` and `make/test.py`; preserve compiler/lock admission, target declarations, test selection and scientific results. Keep checkpoint allowlists and exact volume mutation/recovery, plus benchmark measurement/format/matching. Preserve Docker/Podman compatibility where an actual selected backend needs it; do not retain aliases that fabricate identity. Protected benchmark execution is excluded. |
| Net: `provider`, `geometry`, `worker-cpu`, `checker`, baseline/test roles; no exposed GPU provider profile | Profile builds, `provider/prepare`; checker dependencies/download/check and native-image suites; Uni-Core prepare/offline, geometry/inference/provider tests; package/preparation lock stage/apply and wheelhouse; baseline prepare/run, tensor/model/state parity and qualification; weights download/check/inspect/extract; deployment/maintenance. | Strip common dispatch/transactions from `tools/container.sh`, `tools/checker.sh`, `tools/packages.sh`, `tools/package_inputs.sh`, `tools/wheelhouse.sh` and image/acquisition launchers. Preserve package compiler/selection and explicit reviewed-stage admission, checker inputs, Uni-Core/geometry recipes, reference/science/parity comparisons, and model preparation. Preserve `tools/artifacts.py` hash/member validation, partial resume and durable `data/prepared`; move only its generic execution/log lifetime. |

The SDK is also a consumer: checker, package/release qualification, delivery/proxy
build/test/deploy operations and network/identity tests must use the shipped
operation owner. At the census its recorded test operation admitted only one worker.
The replacement must own an ordered set of exact workers and their individual
logs without closing a multi-worker lane after the first one. Sequential science
stages and parallel independent suites remain distinguishable.

Additional host clients are in the change-impact set:

- **nmr-input:** `test`, `test/operator`, `test/package`, `package/build`, fixture
  acquisition/generation and release prepare/publish. Replace the generic
  subprocess/create/CID/attach/remove and base-image acquisition in
  `infrastructure/container.py` and `infrastructure/fixtures/run.py`; preserve
  specimen generation, parser assertions, package/wheel construction and its
  release artifacts. It becomes a seventh host adopter. It must not depend on
  borrowing a provider checkout to maintain its package. Qualify fixture-image
  acquisition/build, specimen generation, package/test execution and artifact
  publication as separate actual callers, including interrupted cleanup.
- **Wheelhouse maintainer tools:** `image`, `package`, `test`, repository/unit/
  integration checks and release publication use `make/run.sh`. Its resolver
  remains the package authority, while its own host Engine/process/logging and
  acquisition callers must adopt the same host owner. Current source packaging
  and checks now use a prepared immutable tool image without implicit builds;
  that separation does not yet replace its raw host controller. Its normal
  image, package, test and publication callers each need receipt/log/cleanup
  coverage; testing only the resolver does not qualify maintainer-host adoption.
- **nmr-api-v1:** its separate host pin is 0.6.17. It does not consume the shared
  deployment API, but its acquisition/cleanup callers do consume native signal
  and acquisition owners. The old native owner rearms ignored cleanup signals;
  `tools/host/acquire_dependencies.sh` ignores them before a nested cleanup
  call. Include an ordinary source refresh and that real cancellation regression
  for the affected contract. Do not infer that an absent deployment dependency
  makes every host change irrelevant. This is a narrow host compatibility
  obligation, not a rewrite or activation of the API service.

Reference and science lanes retain their exact assertions and run requirements.
Their Engine execution, route, logs, cleanup and publication do not become
domain science merely because they live in a scientific test script. Other
clients of a changed public host API must be found before that API is released;
changes to unaffected APIs do not justify unrelated repository rewrites.

### Authorized recording feature

The user explicitly selected initially enabling recording for all Jobs, operator
access, SDK/provider ownership, and background-only behavior with no effect on
normal operations. The API's possible future opt-in/out signal is TBD; that does
not revoke the initial authorization or make API storage part of this feature.

Before implementing the single SDK writer, freeze its capture/read/retention
contract: which provider-stage events and model/tool messages are retained;
known-secret redaction; private operator access and supported retrieval;
bounded storage and deletion of finished versus active records; explicit gaps;
and shutdown/storage-outage behavior that cannot block or replay work. Recording
must not become the model-handoff history store or ordinary public Attempt
history. Each applicable provider adopts that one SDK feature when qualified.
It remains part of the broader common-floor goal. It is not a prerequisite for
replacing the host controllers, nor may the host cutover be counted as recording
completion.

Feature acceptance is separate from the host cutover: exercise recording
disabled/enabled, queue pressure, storage outage and shutdown, with identical
normal operation outcomes, explicit recording gaps and private operator access.

## Common repository and operator contract

- One normal vocabulary for prepare, lock, acquire, offline build, test,
  config/status/logs, up/down, image retirement, temporary-run cleanup and
  source update. Use the established explicit engine, profile, deployment,
  wheelhouse, interface and test selectors consistently. Product profile names
  remain meaningful; old generic aliases disappear in the cutover.
- Independent unit modules use the common parallel runner, normally four
  workers, with a warning for unintended serial execution. Explicitly
  timing-sensitive tests and heavy scientific gates retain their declared
  scheduling/resource constraints.
- Discover supported profiles and role membership from existing authored
  declarations. Adding a normal CPU role must not require editing another
  allowlist, a copied controller or SDK provider-name cases.
- Authorized CPU deployment configuration has one home:
  `deployments/<deployment>/config/provider.toml`, presented through one common
  read-only runtime configuration directory. Preserve per-Attempt snapshots and
  make supported atomic host updates visible to subsequent operations.
  Keep credential locations and grants explicit; this convention does not move
  keys into public configuration or give them to scientific workers.
  Protected GPU deployment declarations and the configuration paths they consume
  stay unchanged; they are an explicit unconverted interface, not an alias or
  duplicate configuration created for the CPU cutover. Do not claim uniform
  layout for those excluded deployments or edit their Compose paths incidentally.
- Locks and generated install projections have one authority. Remove redundant
  consumer pins for dependencies owned by the shared SDK; retain independently
  required scientific/runtime constraints. Resolve conflicts at their owner and
  test them; never bypass the resolver or hand-edit generated locks.
- Durable model/checkpoint/prepared data live outside bounded temporary cleanup.
  A normal invocation owns its inputs, outputs and private logs. Finalized runs
  are read-only after writers/borrowers have joined; this is filesystem policy,
  not a claim that the Unix owner cannot undo permissions.

## One complete cutover

The unit of acceptance is the whole SDK-plus-consumer candidate set. Source work
can proceed in parallel and be committed in coherent pieces on the cutover
branches. No provider-by-provider permanent partial architecture is an endpoint.

### 1. Close the design and coverage contract

- [x] Complete two independent worker passes and a coordinator source pass.
- [x] Census exposed maintained operator lane families and current CPU
  role/profile in the six repositories, including scientific utilities and
  test-only roles, and the affected nmr-input/API host clients, as mapped above.
- [ ] Confirm each exact current target against that family census while
  preparing its consuming patch; classify unrepresented behavior before deleting
  the old path. Protected/live exclusions require an explicit source row.
- [ ] Freeze the shared operation interfaces and the exact old-code deletion
  map. For each retained adapter, identify the fact or scientific decision that
  the SDK cannot derive. Historical layout is insufficient justification.
- [ ] Decide the common package-lock path and derived-format requirements by
  exercising the actual CPU dependency graphs, SDK constraints and toolchain
  declarations. Tool limitations are fixed once at the tool owner.
- [ ] Prove an interface-bound cold-bootstrap/base-image design at the common
  route owner using an established OCI tool/protocol implementation. Docker
  daemon `pull` cannot promise binding to a host interface. Do not hide that
  capability gap behind an environment variable or introduce a handwritten
  registry protocol implementation to bypass it.
- [ ] Replace the frozen local Magnet experiment with the selected shared
  contract; do not merge its extra controller as a separate workaround.

### 2. Construct the entire replacement before production activation

- [ ] Consolidate the shared operation, build/package, test/log, image-retirement
  and read-only deployment paths in the SDK. Reuse existing code/authorities;
  delete displaced SDK-internal copies as well as provider copies.
- [ ] Close shared runtime/reporting gaps required by current caller adoption at
  their existing owners. Keep the separately specified recording feature at the
  SDK owner; no provider-local interim writer.
- [ ] Prepare all six provider consuming patch sets together: ordinary Make front doors,
  pure domain projections, normalized authorized CPU configuration homes, exact pins,
  generated locks and the full deletion set. Include nmr-input as an explicit
  seventh host adopter/qualification set: `infrastructure/container.py`,
  `infrastructure/fixtures/run.py` and the maintainer package acquisition calls
  must use the shared engine/network/cleanup owner, while its package artifact
  construction and publication remain its separate product contract. Census
  other host-archive clients, including the API repository, for affected public
  interfaces; either prepare their necessary adoption in the same candidate set
  or demonstrate why their consumed contract is unchanged.
- [ ] Include Wheelhouse's maintainer host callers in the same adoption set,
  while preserving its independent runtime zipapp/package authority.
- [ ] Prepare common conformance in the existing SDK qualification suites,
  with each provider's real Session/tool/input binding and
  contained scientific port. Reuse the existing generic TLS/API/queue/lifecycle
  fixtures; there is no issued test-support distribution. If shared executable
  helpers must cross repositories, define their test-only consumption contract
  before interface freeze, preferably using the existing SDK source artifact
  that already includes tests. Prove normal acquired-artifact consumption;
  do not import another checkout's private fixtures, duplicate the generic
  protocol, or add a new runtime dependency merely to distribute test code.
- [ ] Qualify candidate archives and all consuming callers in contained captures
  before publication. Candidate testing may use the normal explicit importer;
  production adoption uses the public release and regular acquisition. Record
  consumer compatibility in the normal qualification owner, without cyclic
  committed release hashes or hand-authored qualification scripts.

### 3. Prove the complete architecture, not just current examples

- [ ] A normal new CPU profile is added in its declarations and is discovered by
  the shared prepare/lock/acquire/build/test/cleanup path without copied code.
  Use a contained Chef/Mol checkout: add the role to `compose/images.yaml`,
  `builds/<role>/pyproject.toml` and its actual Dockerfile/input declarations.
  Assert discovery and selection at each fixed operation without editing an
  SDK provider-name case, copied controller, separate `PROFILES` list or
  test-only registry. The fixture must exercise the same authored-source
  discovery as normal Make, not supply the owner's answer directly.
- [ ] One shared cancellation or logging correction reaches all applicable
  consumers without mirrored policy edits.
- [ ] Source/manifest, missing image/tool, permissions and local output failures
  before dispatch become known failed/refused operations with no false Engine
  obligation. The owner, not client status or a caller flag, establishes that
  no effect was dispatched.
- [ ] A held worker and held cleanup survive repeated caller signals; no next
  phase, publication, lease release or input deletion precedes actual join.
  Ordinary exits 129/130/143 remain distinct from observed cancellation.
- [ ] Lost or unobserved Engine outcomes remain unfinished and protected. The
  normal recovery lane uses the original job/resource identity and actual
  backend evidence. Missing containers, elapsed time and a readable IID alone
  cannot manufacture settlement. A backend that cannot provide required proof
  is a blocking capability gap, not six caller-specific exceptions.
- [ ] Actual merged grants preserve platform, mapped identity, limits, read-only
  inputs and required checkpoints. No duplicate mounts, dropped resources,
  leaked credentials, hidden default network or incidental writable source.
- [ ] Console output and bounded private stdout/stderr are both exercised;
  truncation and reporting/storage failures remain explicit. No extra pipeline
  or output drainer may outrun the operation's cleanup owner.
- [ ] All six real provider bindings pass refusal, malformed correction,
  endpoint exhaustion, deadline, exclusion and following-Job cases through
  signed/local API and delivery boundaries. Assert meaningful permitted type,
  step and values, no foreign input/secrets, no rejected science, terminal ACK
  ordering and exact retirement. Do not inject a prebuilt AnalysisFailure as
  proof of the real interpreter path.
- [ ] Schema constraints and optional/null values come from the same scientific
  definitions as validators. Test actual advertised schemas and dispatchers.
- [ ] Trace every applicable uploaded-input path from SDK grants, immutable
  bytes and resource lifetime through nmr-input discovery/binding/decoding to
  the provider's scientific conversion. Prove installed reader/caller pairing,
  source capacity, rejected source data and foreign-Job exclusion. Typed/prose
  products without this duty are N/A by their actual input contract; matching
  input-library pins alone do not prove integration.
- [ ] Normal retirement reclaims obsolete owned images/runs while preserving
  active graphs, borrowed assets, selected outputs and genuinely unsettled work.
  Terminal sealing and normal cleanup work together without manual chmod/editing.
- [ ] Prove the complete candidate's cold-route and offline-build capability
  with an isolated relevant cache and selected Engine store, without changing
  incumbent assets or services. The actual ProArt public acquisition/build is
  the postpublication obligation below; do not demand unpublished public bytes
  or count synthetic route fixtures as actual ProArt acceptance.
- [ ] Independently audit absence of displaced generic authority across all
  repositories, and verify every exposed lane is accounted for. Ruffer checker
  and formatter run before and after changed Python code; fix the hot findings
  without unrelated sweeps. Parallelize independent checks; serialize genuinely
  timing-sensitive or heavy scientific runs.

### 4. Publish and switch the complete consumer set

- [ ] Publish the qualified shared release through the normal release owner,
  then verify exact public bytes and acquire them through each ordinary updater.
  Recheck candidate/public identity and dependency compatibility before starting
  the activation window. Host archive and runtime wheel versions are separate
  artifacts; rebuild/advance only the roles whose actual inputs changed.
- [ ] Respect the artifact dependency order: qualify/publish the required
  Wheelhouse runtime capability first, then the SDK host archive that selects
  that exact tool, then complete all source adoptions including Wheelhouse's
  maintainer host calls. Keep tool-runtime changes separate from host-only
  adoption so neither public artifact points at an unpublished prerequisite.
  Prepare and qualify the complete candidate before activation; this ordering
  does not authorize intermediate provider rollouts or new local controllers.
- [ ] Commit/push all six complete provider consuming changes and nmr-input's
  host adoption plus Wheelhouse's maintainer-host adoption, including their
  deletion sets and ordinary exact-release
  acquisition. Complete the API's narrow source refresh and cancellation
  compatibility proof as well; neither library nor API needs service activation
  for this host obligation. A runtime protocol change has a separate receiver
  gate: prove the deployed API/delivery accepts it, or qualify and deploy the
  required receiver correction before activating producers. Remove displaced
  CPU configuration paths, aliases, loaders and generic controllers in the same
  cutover. Preserve the explicitly
  excluded protected configuration interfaces. Update current documentation and
  normal help together.
- [ ] Activate the qualified six local CPU graphs through maintained up/down
  paths, then the four authorized ProArt CPU graphs through their own WLAN
  acquisition/build/deployment paths after immutable public readback. ProArt
  acquires its own sources, tools, bases/frontends, wheels and required assets
  through normal lanes, with clean-relevant-cache and offline-build proof; no
  FW bundles, implicit pulls or default-route fallback. Preserve scientific
  assets, credentials,
  queues and non-target services; no protected GPU activation or new live Jobs.
- [ ] Verify installed dependencies, image identities, actual grants, expected
  health/readiness, zero early restarts and accepted post-start Hellos. Distinguish
  source, candidate qualification, built image and deployed acceptance.
- [ ] Perform a final whole-cutover audit against this contract and note 141.
  Close only demonstrated obligations; name genuine external/protected blockers
  precisely. No remaining CPU generic controller may be classified as a
  scientific difference to make the checklist green.

## Parallel work and integration order

| Workstream | Concrete result | Dependencies and gate |
| --- | --- | --- |
| Shared effects and tests | One project-root-aware host operation owner, multi-worker logs, run settlement/cleanup and shared retirement; SDK self-adoption. | Build on the existing native/acquisition/run owners. Prove the actual Make cancellation boundaries before exposing a public interface. |
| Bootstrap and package/build | Normal selected-route acquisition including cold bases; fixed package/build operations consuming current product declarations and actual Wheelhouse selections. | Route/bootstrap proof and real dependency-format compatibility precede interface freeze. Use the shared effects owner; do not create another native supervisor. |
| Runtime conformance | Shared diagnostic/reporting corrections, real six-provider refusal/next-Job and uncertainty bindings, and schema/validator agreement. | Independent of host extraction; preserve existing scientific results and prove receiving API/delivery compatibility before any changed producer is activated. |
| Background recording | One SDK/provider capture/read/retention implementation with private operator access and explicit gaps. | Follow stabilized diagnostic/conversation boundaries; urgent failure-path repairs take priority. Queue/storage failure must never alter normal processing or become an admission gate. |
| Consumer replacements | Complete Chef/Mol, SECS/Magnet and Peak/Net patch sets, nmr-input host adoption and the narrow API source compatibility update, with mapped deletions and uniform authorized CPU config/front doors. | Read-only role/grant/recipe work can run in parallel. Effect edits consume the frozen shared interface. No provider-local alternative when that interface is insufficient. Host-only adoption needs no library/API service activation; changed runtime protocols require deployed receiver compatibility before producers. |
| Conformance and change-impact proof | Shared fixture support plus all real provider bindings, nmr-input host callers, narrow API compatibility and evolution/cancellation/cleanup regressions. | Tests can be developed independently of implementations against the explicit contract. Auditors receive criteria and current bytes without a requested score or conclusion. |
| Integration, release and adoption | One coherent qualified candidate set, normal public release/readback/acquisition, then FW six/ProArt four CPU acceptance. | Coordinator adjudicates findings and owns tracked integration. Finish all replacements before activation; serialize heavy/timing-sensitive tests and host mutation windows. |

The coordinator checks the complete candidate for duplicate authority and real
ordinary-change behavior. Independent workers challenge ownership and failure
semantics; independent test work challenges the contract rather than mirroring
the implementation. Small audited commits keep work reviewable, but completion
is judged once against the entire map. There is no repeated design/release/
provider-pilot loop for each individual infrastructure function.

## Candidate implementation and remaining design gates — 2026-12-05

Work now proceeds on `shared-infrastructure-cutover`; the complete replacement
and qualification gates still apply before publication or activation.

The existing SDK test operation now admits ordered sequential workers, retains
separate private `logs/worker-N/{stdout,stderr}.log` files and records exact IDs,
client/capture status and observed container exit. Direct live output is
preserved. Limits are 64 workers, 16 MiB per file and 32 MiB of retained host
logs per lane. Engine rotation remains a separate per-container limit.
An unsuccessful worker or known local refusal cannot become success merely
because a caller catches its status. Unknown creation/removal stays protected.

The first operation/log candidate passed 15 operation/log tests, 15 existing
native-operation tests and four ordered-retirement tests. Its normal records are
`tmp/20261205-063841-541430_test`, `tmp/20261205-063933-520340_test` and
`tmp/20261205-063933-511411_test`. Coverage includes distinct sequential logs,
aggregate bounds, swallowed failures/refusals, live output, repeated signals
during held cleanup, retained input and checkout lease, and uncertain Engine
outcomes. Independent actual-diff review confirmed the swallowed-failure defect;
the correction and its regressions are included. Ruffer checker/formatter ran
before and after; relevant hot findings were corrected, existing unreviewed
findings remain. Two adjacent distribution files have formatter-only changes
whose Python ASTs are unchanged. Those records predate the public-closure
candidate below and do not prove its adoption.

The public-closure candidate now derives its helper paths from its own source
directory and takes the consumer checkout explicitly for Git, the root-inode
lease and dated records. Identity projection separately receives the verified
acquisition bundle it uses. Generic client/context/inspection/lease validators
have one canonical `host/tools` home; the old SDK implementation paths are
deleted. The acquisition owner shares the same container-ID validator, without
an additional archive copy. Existing SDK Make, release, checker, package,
delivery and network callers use this closure. Only
`operations/docker/sdk_operation.sh` retains SDK-specific image selection:
it invokes the shared finalizer once and considers automatic retirement only
after successful cleanup and lease release.

An independent audit found and corrected a known pre-dispatch failure that had
been presented as unknown Engine cleanup. Failed Docker-client preparation now
refuses subsequent dispatch, removes unused operation scratch and releases its
lease while preserving the separate private setup cause. Genuinely unknown
create/native/acquisition outcomes remain protected.

The committed public-closure candidate `54faf82f` passed nine maintained focused
modules, 141 tests: extracted bundle 9, operation
logs 15, native-operation/identity 16, ordered retirement 4, acquisition scope 49,
Engine-cache caller 6, publication 19, old-delivery retirement 6 and deployment
17. Final bundle and operation proofs are
`tmp/20261205-082044-796324_test` and `tmp/20261205-082049-072390_test`;
the log/held-lease proof is `tmp/20261205-081403-854962_test`, acquisition is
`tmp/20261205-081336-685602_test`, and ordered retirement is
`tmp/20261205-080744-215700_test`. The extracted owner runs beside a distinct
consumer checkout and unrelated ambient root; logs and records belong only to
the explicit consumer. Its bytes match the canonical source. Independent
source/failure review was clear after the preparation correction. These are the
committed closure's results; the later bounded-reporting candidate
is described in the grand plan above.

Ruffer checker/formatter ran before and after on affected Python files; hot
findings were corrected without an unrelated sweep. The latest broader quality
attempt, `tmp/20261205-081603-178337_test.failed`, ran 508 tests and reported
43 failures and three errors. Relevant new assertion/layout findings were
corrected afterward; no whole-quality green claim is made. The remaining
source-quality inventory and its scanning of old private workflow outputs
require their own closure. Do not widen permissions or erase private evidence
to make that scan pass. Fixed shared source-capture/test/package/build/retirement
operations, all consuming replacements and full public qualification remain
open.

The later bounded-reporting change queues final warnings until cleanup, lease
release and outcome publication have finished, then makes one bounded print-only
attempt through the existing native supervisor. Private cleanup has bounded
native evidence rather than writing failures directly into the caller's pipe.
Actual full unread stdout/stderr tests preserve success, original worker failure
and genuinely unfinished cleanup; they do not use nonblocking pipe writes or an
output drainer. The committed pre-change reporter hangs until the fixture's
15-second watchdog in `tmp/20261205-083959-890425_test.failed`.

The final composition regression first exposes success being rewritten to
exit 2 in `tmp/20261205-090440-480674_test.failed`, then exposes automatic image
retirement starting after an unknown reporter fact in
`tmp/20261205-090509-209187_test.failed`. The corrected final suites pass 21 and
17 cases in the records above. Reporter failure cannot change the settled
primary record/status or replay effects; the SDK adapter does not start image
retirement on an unconfirmed native fact. A prior unknown fact prevents another
native reporter from starting at all. Its queued diagnostic is attempted as a
private, capped 64-KiB `logs/finalization.log` under the retained run; the
regression checks no native dispatch, unchanged uncertainty and mode 0600.
The extracted bundle and ordered-retirement suites also passed nine and four
cases before the final no-reporter-on-unknown correction, in
`tmp/20261205-090642-624578_test` and
`tmp/20261205-090642-585397_test`; the final 21/17 runs exercise that correction.

Independent final review is clear for the recorded operation boundary after
the no-further-native correction. It identified a remaining non-test evidence
edge: if private cleanup becomes unconfirmed after deleting operation scratch,
an operation without a dated run may have no surviving directory for the queued
final diagnostic. Its unknown retirement/status is preserved, but diagnostic
retention is not proved. Close this through the normal dated-record ownership
for fixed shared transactions; do not add a separate fallback logger or count
all unrecorded SDK callers as complete. The separate existing SDK image-retirer
also remains part of the shared-retirement cutover, not this reporting proof.
Ruffer checker and formatter ran before and after the two Python fixtures;
new hot-code naming/layout findings were corrected and return annotations added.
The log fixture retains 42 unreviewed findings, while the operation fixture's
existing inventory falls from 105 to 102; neither is presented as whole-file
quality green. No runtime wheel, provider service or public release changed.

The concrete package-contract audit also identified prerequisites at Wheelhouse,
rather than scientific reasons to retain other lock controllers:

- Peak needs explicit PEP 735 group selection. Current Wheelhouse reads static
  project dependencies in the published release; its CPU Torch artifact already
  fits the existing exact wheel/source declaration. Candidate `c43aeba` on
  Wheelhouse's `shared-provider-lock-contract` branch now adds selected groups
  using the already-pinned Packaging 26.3 API, with no new dependency or custom
  group parser. The delegated offline real-resolver suite passes 51 tests and
  all 143 repository checks pass. CLI tests preserve native exception-group
  child reasons, and source preparation remains independent of group selection.
  Ruffer checker/formatter ran before and after; final local layout corrections
  retain the tested AST. Publication and provider adoption are still open.
- Magnet needs captured issued SDK constraints, previous-lock preferences and
  an explicit selected upgrade set. Net needs the same previous-selection and
  selective-upgrade semantics before removing its reviewed stage/apply owner.
  Wheelhouse candidate `0c2c892` on the same cutover branch now supplies
  `--constraints`, `--seed-lock` and repeatable `--upgrade-package` at the
  existing resolver owner. Issued named requirements constrain both versions
  and selected wheel hashes; resolver/source directives and context-dependent
  extra/group markers are refused. A complete valid prior Wheelhouse document
  supplies uv's soft version preferences, with current artifact and metadata
  evidence reconstructed independently. Seeds do not undergo installation
  selection for the old target, and an atomic in-place seeded update preserves
  the previous output on failure. Unselected constraints do not add unrelated
  kernel identity restrictions.
  The final delegated offline lane passes 63 tests with real uv 0.10.0,
  including selective upgrades, incompatible preferences, changed publisher
  evidence, issued hash refusal, target independence, CLI composition and
  bounded special-file refusal. All 143 repository checks pass. Two independent
  source/failure reviews and the coordinator review are clear after corrections.
  Ruffer checker/formatter ran before and after; unrelated checker findings
  remain. Final local formatting corrections preserve the tested AST, and
  strict repository checks remain enabled. This is candidate capability proof,
  not a Tool release, actual provider-graph qualification or consumer adoption.
  The initial conversion of existing non-Wheelhouse selections still needs an
  evidence-backed migration; neither fabricated artifact records nor hard pins
  masquerading as soft preferences are acceptable substitutes.
  The additional read-only consumer check confirms Magnet's provider/runner
  `requirements.lock` files and Net's `requirements/{inference,preparation}.lock`
  are hashed pip selections, without publisher URLs or raw metadata digests.
  Their first conversion therefore uses one normal metadata-only resolution
  constrained by the entire existing profile lock. Admit it only when the
  package/version set is identical and every selected target wheel hash was
  already allowed. This recaptures missing evidence without a version update;
  it is not the ordinary soft-preference upgrade path. Then retain only the
  Wheelhouse envelope as selection authority and generate required pip install
  projections from it. No permanent second format/resolver path is introduced.
- Chef/Mol/SECS already use the Wheelhouse envelope. The canonical application
  selection will be `wheelhouse.lock`; hashed pip requirements and other needed
  install forms are mechanical projections. Keep distinct target locks and
  issued SDK release locks with their actual owners.

The tool must support and prove those contracts before replacement lock APIs
are frozen; no blind fresh solve, hand-edited lock or dropped constraint counts
as migration.

Read-only host probes confirm normal-user WLAN socket binding on both FW and
ProArt. Both have Podman and Python 3.12, while their selected science engines
are Docker with containerd image storage. Thus a pull into Podman's separate
store is not successful acquisition for the selected Docker engine. The route
candidate reuses the existing interface-bound proxy and an established OCI
tool, but still requires proof of exact digest/platform preservation through
local import and offline use in the selected store. The host proxy capability
below reuses the existing entrypoint without forging a container marker. Normal
downloader integration, Python 3.12 qualification and OCI transport/import are
still open. No image pull, transfer, new service or rollout is claimed by those
permission/store probes.

### Canonical proxy available before the first image

The same `provider_core.bound_http_proxy` direct-interface entrypoint can now
run from the extracted acquisition source without an installed SDK, site
packages or a container marker. The low-level proxy, formatter and protocol
modules are importable libraries; importing them starts no listener or transfer.
Process admission remains at the actual effect boundary: relay mode still
requires its container-launcher marker, and `acquisition_tool.gateway.main()`
checks that context before argument parsing or dispatch. Other operational SDK
guards are unchanged. There is no second proxy, host-only flag, wrapper module
or copied transport implementation.

The existing archive closure already includes these canonical modules and their
standard-library type helpers. The regression builds and extracts that actual
closure separately from the SDK, then runs with `-I -S -B`, an empty environment
and assertions that loaded SDK modules come from the extracted tree. It proves
real device-bound loopback HTTP forwarding and a CONNECT byte tunnel, fixed
502 refusal of a closed destination without its path canary in the reply/log,
missing-interface refusal, private nonreplacing readiness, and rejection of
uncontained gateway/relay modes. No external endpoint or model was contacted.
The old guarded source fails the no-marker entrypoint case in normal record
`tmp/20261205-093408-259490_test.failed`; the final 12 bundle cases pass in
`tmp/20261205-094748-219772_test`.

Delegated installed-source checks pass 27 proxy cases, 27 adversarial protocol
cases and five Unix gateway/relay cases with `TEST_WORKERS=4`; installation
contract checks pass nine cases, including the existing operational import
guards. Their normal records are respectively
`tmp/20261205-094721-301813_test`,
`tmp/20261205-094746-768197_test`,
`tmp/20261205-094810-650245_test` and
`tmp/20261205-094835-879717_test`. The 49 existing acquisition-scope cases also
pass in `tmp/20261205-094752-519953_test`. Two independent actual-diff reviews
found no blocker. An additional six-provider/SDK-tool source-impact review found
no effectful entrypoint relying solely on a removed transitive guard; those
callers retain their own admission, so no consumer guard adapter is needed.
Ruffer checker/formatter ran before and after all nine Python
files; the initial formatting preserved their ASTs. New hot-code naming,
annotations, imports and test structure were corrected without sweeping the
existing inventory. The bundle fixture's 84 pre-existing naming findings remain;
the new fixture adds none. No whole-quality green claim is made.

These are 129 focused checks of the candidate capability, not proof that normal
source updating or base-image acquisition is already WLAN-bound. The updater's
ordinary urllib fetch is unchanged, the extracted runtime proof used Python
3.14, and the full SDK still requires Python 3.14. The source subset must receive
its own real Python 3.12 qualification; neither a syntax check nor ignoring wheel
metadata qualifies it. The selected science Engine was separately rechecked
through the explicit shared context/client owner: client/server 29.10.1 and
`io.containerd.snapshotter.v1`. A reader's failed lookup of an ambient
`unspecified` socket is not an Engine capability blocker. Neither a cached proxy
container nor a copy into Podman's separate store can close the cold-start gate.
All complete-candidate, publication and consumer-adoption gates remain open.

The normal offline `package/build` owner also completed on source `5c7982c9`
and produced its nine private artifacts in
`release-artifacts/cutover-host-proxy-5c7982c9`. The wheel SHA-256 is
`7e26c19eff34b59e18cf516e1cae834b6fcf26beb91e0b86afb654dc4c33b3a7`.
This proves artifact construction, not installed qualification, Python 3.12
bootstrap execution, public identity or consumer adoption. Its 0.15.10 filenames
do not authorize replacing the different, already-public 0.15.10 artifacts.

## Completion decision

The cutover is complete when an ordinary maintainer changes common behavior at
one shared owner and every applicable provider receives it through its normal
workflow; product changes remain local declarations/science; old authority is
gone; and failure, recovery, logs, cleanup and deployment work through those same
front doors. Matching versions, helpers present on disk, passing SDK tests alone
or five successful provider rollouts do not establish that end-state.
