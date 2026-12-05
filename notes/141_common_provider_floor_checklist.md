# Common provider floor: criteria and stocktake

Initial assessment: 2026-12-02; current stocktake updated 2026-12-05. Scope: ChefNMR2, MolDeTr, SECS, Magnet,
NMRPeak and NMRNet. This checklist tracks the initial assessment and the subsequently authorized
common-floor implementation. On 2026-12-04 the user authorized updating and
booting the ProArt CPU deployments; that priority supersedes earlier ProArt
deferrals below. Protected GPU science changes and GPU activation remain held.

The active infrastructure execution contract is now
[the complete shared-infrastructure cutover](155_shared_infrastructure_cutover.md).
It was synthesized from two independent worker passes and a coordinator source
review after the user stopped local adapter repair. Existing acceptances below
remain evidence for their stated scopes; they do not close that whole cutover.

## Current diagnostic capture rollout — 2026-12-05

SDK 0.15.10 is public from source `f1a5ad93`, with immutable package index
`9d162fe0`. Its normal four-worker qualification passes 1,426 unit tests in
191 modules, 18 contract, 352 integration, 18 rebuilt-contract and 319 native
tests. The existing source-rebuild checks also pass. Exact artifacts and logs
belong to `release-artifacts/v0.15.10`; publication is separate from adoption.

nmr-input 0.2.6 is public from `c4a6e20`, index `8c2530e`. Its public dependency
range accepts compatible diagnostics 0.1 patch releases, while qualification
and deployment locks select exact artifacts. The old exact 0.1.1 library pin
would conflict with SDK 0.15.10's diagnostics 0.1.2 selection. The normal package
suite passes 132 tests at the 0.1.1 minimum, then 13 operator tests and 132 tests
on each issued/rebuilt wheel at selected 0.1.2. Parser and science source are
unchanged. Normal release records are under `nmr-input/tmp/release/v0.2.6`.

| Local CPU provider | Source and normal deployment | Current patch acceptance |
| --- | --- | --- |
| Chef | `4b45607`; `chefnmr2-repro/tmp/20261205-044334-485914_deployment` | Both roles report SDK 0.15.10 / diagnostics 0.1.2, run without devices and have zero restarts. Accepted Hello `2026-12-05T04:43:50.606019Z` follows their `04:43:40Z` starts. Both offline builds pass; a coordinator rerun confirms 3 normative plus 36 adversarial provider tests, 39 total. |
| Peak | `91b7388`; `nmrpeak-repro/tmp/20261205-044406-811173_deployment` | All three roles report SDK 0.15.10 / diagnostics 0.1.2, run without devices and have zero restarts. Accepted Hello `2026-12-05T04:44:36.112259Z` follows their `04:44:18Z` starts. All three offline builds and the 12 installed provider-composition tests pass. |
| Mol | `5cd0fef`; `moldetr-repro/tmp/20261205-050049-279987_deployment` | All three roles report SDK 0.15.10 / diagnostics 0.1.2 / input 0.2.6, run without devices and have zero restarts. Accepted Hello `2026-12-05T05:01:09.327776Z` follows their `05:01:00Z` starts. Both offline builds and 12 provider tests pass. |
| SECS | Dependency source `979537d`, test-only successor `8e7c2ac`; `secs-repro/tmp/20261205-050725-892655_deployment` | Both roles report SDK 0.15.10 / diagnostics 0.1.2 / input 0.2.6, run without devices and have zero restarts. Established `localhost-mock-index` mode is preserved. Accepted Hello `2026-12-05T05:07:48.835447Z` follows their `05:07:38Z` starts. Both offline builds, 95 provider tests and 81 input tests with 16/16 support checks pass. |
| Net | `9483023`; `nmrnet-repro/tmp/20261205-050236-082775_deployment` | All four roles report SDK 0.15.10 / diagnostics 0.1.2; both geometry consumers report input 0.2.6. API and prediction roles intentionally do not install nmr-input. All run without devices and have zero restarts; the three native healthchecks are healthy. Accepted Hello `2026-12-05T05:05:51.891856Z` follows the provider's `05:02:45Z` start. Provider, geometry and prediction builds and the signed service lane pass. |

Chef's build records are `tmp/20261205-043828-207424_build` and
`tmp/20261205-043840-300095_build`. Its provider test lane emits console output
without a dated worker log; the verified test count is retained above and
lane-owned durable logging remains open. Peak's installed test record is
`tmp/20261205-044204-515743_test`, with its normal `logs/tests.log`.

The Hello timestamps are coordinator read-only PostgreSQL observations retained
in this note, rather than fields in the deployment records. A coordinator
comparison of all 27 public container records before and after the five cutovers
found exactly the 14 selected replacements and 13 unchanged records; that
comparison's result is retained here, while the normal deployment records cover
their selected projects only. All 17 current provider/native containers,
including Magnet's unchanged graph, are running with zero restarts. Net's three
native roles have Docker healthchecks; the other updated roles have
`State.Health` absent. Compose progress wording does not establish a Docker
healthcheck result. Source commits are pushed. The updates preserve scientific
package versions and advance SDK, diagnostics and the compatible input-library
metadata; Chef, Mol, Peak and Net also select IDNA 3.21. The SDK runtime implementation itself is
byte-identical to 0.15.6; the selected diagnostics dependency supplies this fix.
Magnet source/build/runtime acceptance for this patch remains open. Its provider
lock/acquisition path is part of the shared-owner cutover linked above; the
local WLAN candidate is frozen and unqualified. Its runner scientific locks do not need regeneration:
the changed SDK packages are installed separately from that scientific closure.
No ProArt patch rollout is claimed by these local results.

SECS's broader input run exposed one old fixture that supplied an untyped
namespace instead of an SDK-validated acknowledged Attempt. The test-only
successor constructs the real start/admission chain and uses its execution ref
consistently; all existing correction, source and recovery assertions remain.
The input rerun is `secs-repro/tmp/20261205-050555-969709_build`; the provider
run is `tmp/20261205-050025-315101_build`. Ruffer checker and formatter ran before
and after; scoped findings decreased from 216 to 214, with unrelated findings
left outside the change. Normal up emitted different SECS image IDs after this
test-only commit. Direct comparison proves that both final images have the
same ordered rootfs layers, complete image configuration, OS and architecture as
their tested predecessors; no scientific rerun is needed for that metadata
difference. Net's service test is
`nmrnet-repro/tmp/20261205-045847-076526_test`. Its automatic image pruning remains
correctly blocked by the older unsettled `20261202-125845-014167_test.in-progress`;
this rollout did not reinterpret or settle that unknown operation.

Peak's test-only `95cd29d` also adds real local-TLS endpoint exhaustion and a held
request deadline to its signed two-Job service fixture. The original model-report
and history assertions remain. Each case checks FAIL acceptance and actual
interpreter retirement before the following typed Job starts, retained FAIL bytes
after queue reopen, no first scientific call, and exactly one next-Job scientific
call. The 12-case suite passes on SDK 0.15.10 at
`nmrpeak-repro/tmp/20261205-044204-515743_test`; this is not six-provider closure.

## ProArt CPU rollout accepted — 2026-12-04

Advance the existing SDK dependency owners, including shared API/native pins,
through the qualified public 0.15.6 runtime correction and 0.15.9 host archive;
the shared proxy/delivery runtime uses the separately qualified 0.15.5 correction.
The first ProArt CPU acceptance below records the earlier 0.15.4 generation.
Do not retain an older paired SDK
or introduce a second release authority merely to avoid updating a CPU role.
The shared SDK advance may also change the SDK selected by future GPU builds;
GPU scientific dependencies, GPU images and running GPU services stay untouched.

- [x] Prepare the current shared proxy and delivery receiver through the normal
  acquisition/build/deployment lanes, preserving the existing queue and socket
  volumes. Confirm the configured API and model routes before provider cutover.
  ProArt acquisition and the shared proxy must explicitly select WLAN
  `wlp10s0`; neither may fall back to the host's default route. Shared proxy
  interface selection belongs to its existing configuration/connection owner,
  with fail-closed DNS and TCP binding and a managed restart for route changes.
- [x] Activate the prepared API diagnostic-source correction `9823b810` on
  `nmr-vps` before the updated CPU providers begin taking Jobs. The production
  receiver now accepts valid child-subtree input origins while rejecting sibling
  origins. Normal `run/start-and-wait` activated the qualified source after the
  user's approval. No schema change is involved.
- [x] Update and boot MolDeTr with `DEPLOYMENT=nmr-dapp32-com` on `science`.
  The new deployment acquired its verified checkpoint and admitted credentials
  through the existing asset and deployment owners.
- [x] Update and boot Magnet's selected CPU API/native roles on ProArt.
- [x] Update and boot NMRPeak's provider and HF/CHF CPU roles on ProArt.
- [x] Update and boot NMRNet's selected CPU provider/native roles on ProArt.

Each acceptance must distinguish source, acquired artifacts, built images and
running roles. Require the selected installed SDK, exact image identities,
expected read-only model/credential grants, zero early restarts and a fresh
accepted Hello after the new provider start. Preserve non-target containers and
persistent state. No external model replay or newly submitted test Jobs are part
of this rollout. Earlier local acceptance and historical ProArt observations do
not prove these new deployments.

Shared-route acceptance on 2026-12-04: public SDK 0.15.5 and deployment-owner
correction `945e7584` were acquired normally on ProArt. The first live health
check exposed Docker's host-network loopback DNS stub; the corrected owner
uses the existing host DNS capture and projects its addresses into Docker
configuration rather than binding temporary resolver files. The running proxy
selects `wlp10s0`, has exactly `192.168.8.1` in both `HostConfig.Dns` and its
resolver file, and passes TLS health for `nmr.dapp32.com:443` and
`api.openai.com:443`. Ordinary reuse compares the captured DNS grant; queue
inspection does not require DNS availability.

The exact shared image is
`sha256:a04f4c773d30f03b6521229cfaa6dfebf52e5af3ec0b4a81ba3a88af2c4588d6`.
Both proxy and outbox report installed SDK 0.15.5, are healthy, and have zero
restarts after starts at 11:32:00Z and 11:32:53Z respectively. Their three queue
and socket volumes retain their original 2026-10-31 creation identities. The
old outbox exited zero before normal replacement; no queue volume was removed.
The corrected image passed all 12 installed deployment tests on both fw and
ProArt; the existing DNS owner passed seven focused tests and the proxy grant
checks passed 27 cases. Ruffer checker and formatter ran before and after the
Python edits; existing unrelated findings remain. The following acceptances
separately establish production API and provider adoption.

Production API acceptance: both public and provider API roles run the qualified
`9823b810` image
`sha256:36796799d066e916d159d8551aa1519c2e8efcd6f3953d56a16334e0a5e21e38`,
are healthy and have zero restarts. The imported diagnostic validator hash is
`63cc92abe33980b23467d487007eab28ee5274392042ac1371a263de07dee240`.
The existing PostgreSQL container, database and Upload-store identities remain
unchanged; the prior API image remains available. All 2,082 unit tests qualified
this source. No new live Job was submitted for acceptance.

ProArt CPU acceptance, 2026-12-04 (UTC):

| Provider | Source / normal deployment run | Running roles and accepted Hello |
| --- | --- | --- |
| MolDeTr | `bba189b6`; `moldetr-repro/tmp/20261204-133620-394596_deployment` | Provider, worker and input-worker report SDK 0.15.4, run without devices and have zero restarts; Hello `13:36:34.233241Z` follows their `13:36:26Z` starts. |
| Magnet | `2b158f81`; `magnet-deploy/tmp/20261204-132417-308018_deployment` | Provider and E01/E02/G01 report SDK 0.15.4, run without devices and have zero restarts; Hello `13:24:34.054908Z` follows the provider's `13:24:21Z` start. |
| NMRPeak | `b4a4259`; `nmrpeak-repro/tmp/20261204-131457-071267_deployment` | Provider and HF/CHF report SDK 0.15.4, run without devices and have zero restarts; Hello `13:15:18.972756Z` follows their `13:15:04Z` starts. |
| NMRNet | `c0d82635`; `nmrnet-repro/tmp/20261204-141942-561687_deployment` | Provider, prediction, reader and smiles run without devices and have zero restarts on their qualified SDK 0.15.4 images; Hello `14:19:54.117876Z` follows the new provider start. The three native roles are healthy. |

Mol, Magnet and Peak have no configured Docker healthchecks; running state,
successful normal deployment and accepted post-start Hello are their evidence.
Net's three native roles have configured healthchecks; its provider has none.
Checkpoint and credential grants are read-only. Existing Magnet and Peak volume
identities and non-target containers were preserved; Mol's lifetime/session
volumes are new because it had no incumbent deployment. Public configuration
files rejected for group-write permission were changed from 0664 to 0644 without
changing their content, owner or group. No credential permission was widened.

Mol uses the ordinary upstream Git owner on both hosts. The temporary bundle
implementation was removed in `bba189b6`; it is not a deployment prerequisite.
The user-authorized single default-route Git fetch acquired the exact pinned
upstream revision on ProArt, after which normal `make upstream/init` passed.
Other acquisitions and the shared proxy continue to select WLAN explicitly.

Net's normal down retired the old provider and model borrowers. Under the
existing exclusive checkout lease, its two model roots were renamed from
`.work/prepared` into the same canonical `data/prepared` layout used on fw.
The exact path sets, device/inode identities, modes, owners, groups and sizes
were preserved; no model bytes were copied, downloaded or changed. The old
deployment override was removed without an alias or alternate lookup. Two
obsolete same-project `store`/`interpreter` containers were independently
identified as external CONNECT proxies with only socket/resolver grants, not
queues or scientific workers. Supervised SIGTERM positively stopped their exact
identities with status 143; only their stopped container records were removed.
Their bind directories and all volumes remain untouched. This narrow retirement
does not change the scientific provider's zero-exit retirement rule. Normal up
then succeeded with the already-qualified images and the shared WLAN route.

## Approximately four hours of simplification — completed 2026-12-04

- [x] Spend approximately four focused hours simplifying the maintained provider CPU workflows and their shared SDK owners. Continue removing replaced legacy code and paths opportunistically during subsequent work.

| Time | Work | Completion evidence |
| --- | --- | --- |
| 30 minutes | Choose one first slice from the existing responsibility maps: Chef/Mol build orchestration or Mol/SECS source-capacity transport. Retain scientific decisions in their domain owners. | Concrete callers, authoritative facts and deletion targets; no second inventory or framework. |
| 120 minutes | Consolidate equivalent behavior into existing shared owners in small audited slices. Separate pure input projection from effects, and keep cancellation, retirement and publication with the effect owner. | Consumer copies deleted; prove one ordinary shared-rule change or a declared CPU-profile addition in a contained fixture reaches every applicable consumer without mirrored implementation edits. |
| 45 minutes | Delete displaced helpers, obsolete self-tests and unused configuration or path conventions. Converge equivalent configuration homes and remove aliases or alternate lookups together with their callers. | Every removed path has a verified replacement or no remaining consumer; scientific assets, credentials and active resource evidence remain correctly owned. |
| 45 minutes | Run focused behavioral and operator regressions, independently audit the final boundaries, then commit and push coherent slices. Use normal acquisition and deployment for operational changes. | Success, refusal, cancellation and uncertain cleanup remain truthful; no partial migration; fewer duplicated implementations and manual recovery steps. |

Keep protected CUDA work and unrelated user edits outside this pass. At the time limit, record remaining work explicitly rather than introducing compatibility paths or counting an unfinished migration complete.

The pass started at 18:10 UTC on 2026-12-04. Its first completed slices are:

- Net `3e1c0647` removes the displaced API-configuration staging command and
  six helpers/self-tests: 820 lines removed, with the two unique total Upload
  deadline proofs moved into the current SDK-consumer suite. All 20 Upload,
  27 current configuration and 81 operator-input tests pass. The separate
  formatter commit `3e6e815` preserves the API-comparator AST exactly.
- SDK [0.15.8](151_release_v0.15.8.md) puts the duplicated Mol/SECS request
  transport in the existing deployment owner. Their local copies are deleted
  in Mol `908914e` and SECS `242ed4a`; domain configuration, capacity decisions
  and native programs remain local. The real consumer CLIs first fail on the
  old copies' 0666 request mode under umask 000, then pass with the shared
  private capture. Mol's 43 normative and 25 adversarial operator tests and
  SECS's 103 deployment tests pass. Ruffer checker and formatter ran before
  and after the Python edits; unrelated findings remain.
- Release qualification passes 1,423 unit tests with four workers, 18 contract,
  352 integration, 18 rebuilt-contract, 319 native and nine archive tests.
  At that cutover, all six fw and ProArt source checkouts verified the published
  0.15.8 archive, as did the SDK bootstrap. fw used the official offline importer on the
  exact published archive; ProArt used WLAN-bound Git, without an artifact or
  cache transfer. All 25 ProArt container records remain exactly unchanged.
  Direct HTTPS updater interface selection remains open.
- Normal fw Mol and SECS mock-index deployments pass their actual projection,
  native-capacity and configuration probes, each with confirmed retirement.
  Lane-owned evidence is Mol `tmp/20261204-192427-587453_deployment` and SECS
  `tmp/20261204-192518-983431_deployment`. Accepted Hellos at 19:24:43.932608Z
  and 19:25:42.044949Z follow the new provider starts. Image identities and
  all 25 other captured container records stay unchanged; no model run or new
  live Job was used. Runtime packages remain at the qualified 0.15.6 floor.
- SDK [0.15.9](152_release_v0.15.9.md), source `8c132049`, removes the SDK's
  bespoke interface menu. The existing archived operator now owns inventory,
  literal/numeric choice and availability rechecks. Net `2640b73`, SECS
  `2f4a343` and Peak `d0e60d2` delete their copied selection logic, preserving
  each adapter's actual input authority. Peak's parent handoff now says
  `resolved` instead of falsely claiming an interactive choice came from the
  command line; an empty child handoff refuses without prompting.
  All 81 Net operator, 103 SECS deployment and 31 affected Peak tests pass.
  Shared chooser, provisioning, network-gate and archive tests add 26 passes;
  normal publication also passes the full four-worker runtime qualification.
  All 156 runtime implementation files remain byte-identical to 0.15.8.
  All six fw/ProArt host snapshots and the SDK bootstrap now verify 0.15.9.
  This source-only cutover preserves all 27 fw and 25 ProArt container records.
  Actual ProArt selector calls admit `wlp10s0` without a network request.
  Chef/Mol retain their distinct proxy-URL route input; Magnet's narrower
  interface filter still requires separate adjudication, not blind replacement.

Independent source/AST and archive-manifest audits are clear. Chef/Mol build
extraction remains open: moving their copied Python effect controller wholesale
would preserve its cancellation/join weakness rather than separate concerns.
The pass ran from 18:10 to approximately 22:15 UTC. It also closed the known
Chef/Mol CPU configuration-path and refresh gap:

- Chef `ea5555b` moves localhost settings to
  `deployments/localhost/config/provider.toml`; Mol `619eb4c` brings its ProArt
  CPU deployment into that same layout. Runtime providers and manual consumers
  use read-only directory binds; credentials stay separate. The old public
  TOMLs were removed after their file-bind borrowers retired, with identical
  bytes retained at the canonical paths. Chef's protected GPU layout is untouched.
- Real offline Compose parsing checks all three applicable CPU graphs without
  an engine. Real Session tests use atomic replacement and the SDK loader to
  prove the next Session sees its new policy while the old Session keeps its
  captured object. Chef's 63 operator and 36 provider tests pass; Mol's complete
  operator command and 12 provider tests pass. Ruffer checker and formatter ran
  before and after; the new files retain only unreviewed copyright/subprocess
  findings. The SDK loader owns each Session's snapshot; the directory bind keeps
  atomic replacement visible to the next load.
- Chef's normal fw cutover retains its exact image and scientific worker, with
  all 26 other container records unchanged; accepted Hello
  `21:48:03.742555Z` follows the `21:47:53Z` provider start. Mol's normal ProArt
  down, WLAN-bound source fast-forward and up retain the same three images;
  all three CPU roles run with zero restarts and accepted Hello
  `22:10:16.477239Z` after the `22:10:08Z` starts. All 22 non-target container
  records are unchanged, and the four named volumes predate this cutover.
- Byte-identical atomic replacements are visible as new inodes inside the
  running Chef/fw, Mol/fw and Mol/ProArt containers; the SDK reporting loader
  succeeds on both sides. Policy bytes remain unchanged during these operational
  checks. Deployment evidence stays in the normal owners' records: Chef
  `tmp/20261204-214748-345476_deployment`; Mol/ProArt
  `tmp/20261204-220956-006501_deployment` (down) and
  `tmp/20261204-221002-802828_deployment` (up). These coordinator readbacks are
  recorded here, not appended to terminal run files.

The broader common-floor goal remains active. Direct HTTPS updater routing,
build-effect ownership, the remaining configuration/profile census and the
unnecessary-barriers audit still need their own evidence and corrections.

## Verdict

**Partly achieved, not yet fully demonstrated.** The previous host-infrastructure
cutover is complete within its stated scope. All six use released shared host
helpers, dated workflow records and scheduled cleanup. That is a common
foundation, not proof of maximal runtime SDK adoption or a uniform repository
structure. Keep the [completed cutover record](142_provider_cutover_checklist.md) within its original scope;
do not retroactively interpret its completion as this broader claim.

Uniform means the same responsibility has the same authoritative owner and
operator contract. Even means an improvement to that shared responsibility
reaches every applicable provider. Maximal means no provider retains generic
infrastructure that the released shared owner can naturally reproduce while
preserving its required behavior. It does not mean importing every SDK module,
forcing version numbers to match, or moving scientific decisions into the SDK.

## Current incident repair and housekeeping — 2026-12-03–04

**Priority:** finish useful error propagation and the applicable common runtime
floor first. Recording and new image-retirement infrastructure remain deferred;
use existing cleanup owners while functional corrections proceed.

- [x] The initial SDK 0.15.1 rollout was acquired, built, tested and activated
  locally for Chef, Mol and Net. Installed metadata then verified 0.15.1 in all
  nine selected CPU roles, running with zero restarts. Their existing deployment
  receipts retain `logs/installed-sdk-acceptance.json`:
  Chef `20261203-204317-477896_deployment`, Mol
  `20261203-211638-516912_deployment`, Net
  `20261203-205830-751985_deployment`. Fresh accepted Hellos followed each rollout.
  This closes that release's wrapping/delivery correction for these consumers;
  it does not close source attribution or adoption by the other three providers.
- [x] The API's root-only diagnostic-origin predicate is corrected in
  `nmr-api-v1` commit `9823b810`, pushed and activated through the normal
  dev-local owner. All 2,082 unit tests pass; the healthy running provider API
  imports the exact tested source hash. Separately projected source subtrees keep
  their own attribution, and sibling origins remain invalid. The predicate checks
  structural correlation, never source authorization.
- [x] Publish the shared current-Job source-view correction
  ([0.15.2](144_release_v0.15.2.md)) and its capture-time secret correction
  ([0.15.3](145_release_v0.15.3.md)). The final release source is `3ea8de28`,
  immutable package index `0e462622`; exact artifacts and qualification logs are
  under `release-artifacts/v0.15.3`. Full installed qualification passes:
  1,416 unit, 18 contract, 352 integration, 18 rebuilt-contract and 319 native
  tests. A source-only credential is removed from the admitted error and generated
  private evidence before retention; explicit supplied evidence stays exact.
- [x] Carry the correction into the shared delivery receiver, as well as the
  provider producers and API. Its running SDK 0.15.0 still had the root-only
  diagnostic-origin validator and could reject the new source subtrees.
  Commit `7506343a` pins the published 0.15.3 wheel with all 17 other runtime
  wheels unchanged. Ordinary `delivery/prepare` acquisition/build and nine
  installed-image deployment tests pass. The added regression fails at that
  exact validator on the incumbent image, then proves source-tree admission,
  exact temporary SQLite close/reopen and sibling-origin refusal on the selected
  replacement. Normal `delivery/deployment/up` replaced only the outbox and its
  initializer; the queue-volume identity and running proxy were preserved, and
  all other 25 captured container records stayed exact. The healthy running
  receiver reports 0.15.3 and the exact tested validator hash. Readback:
  `nmrnet-repro/tmp/20261204-005629-340528_deployment/logs/shared-delivery-acceptance.json`.
  This is not live-queue byte equality or a new live Job/API publication test;
  the regression's queue is isolated. Producer-only version/readiness checks
  were insufficient to catch this receiving-consumer gap.
- [x] Adopt the source-view correction through real Mol/SECS owners and prove
  local runtime acceptance. Mol source `8d21506` and fixture successor `c24e257`
  are pushed; all three current CPU roles run SDK 0.15.3. Its 32 normative,
  45 adversarial, ten provider and three installed model/expiry tests pass,
  including real worker bounds in correction and terminal feedback, unchanged
  checkpoint predictions, retirement and a following valid Job. SECS source
  `0979cc5` is pushed; 92 provider tests and the actual provider 0.15.3/native
  0.14 CPU end-to-end pairing pass. Its recreated CPU worker is the exact tested
  image; the native dependency declaration remains unchanged. Known source-backed
  failure reaches the durable relay while failed cleanup retains its claim;
  same-owner settlement does not replay interpretation and the following Job
  succeeds. Both normal local rollouts have exact installed-source/SDK proof,
  zero restarts and fresh accepted Hellos. Acceptance records:
  Mol `tmp/20261204-003139-113694_deployment/logs/installed-source-acceptance.json`;
  SECS `tmp/20261204-002014-017953_deployment/logs/installed-source-acceptance.json`.
  SECS remains `localhost-mock-index`, not full-index qualification. Net's
  source-rejection attribution requires its own policy/selection proof and must
  not be granted wholesale.
- [x] Carry Net's selected source refusals through typed worker replies and the
  current Attempt owner. Source `ef07140`, the native-only import correction
  `5cee39a`, and formatter successor `8f03a3c` are pushed and locally deployed.
  Bare worker rejections retain their diagnostic without a source grant;
  `InputPreparation` binds the selected source only after checking the actual
  acknowledged Job, Upload workspace and verified input revision. Correction and
  terminal projections retain the original reader cause, while credentials and
  foreign-Job facts remain excluded. Concrete reader/chooser cleanup failures
  keep their original owners and do not trigger science or preparation replay.
  The source qualification passes 275 consumer, 25 protocol/archive, six actual
  native-reader, 18 Upload-ownership and three signed JobService tests. These
  are complementary proofs, not one native-reader-to-model-to-signed-terminal
  test. The API image's real import check caught an eager `nmr_input` import;
  it now remains inside the three geometry operations, without expanding the
  API dependency lock. All three ordinary offline image builds pass, followed
  by four actual provider-image runtime and two installed SDK composition tests.
  Normal local `up` accepts all four final roles on SDK 0.15.3, with exact source
  hashes, zero restarts, three healthy native roles and a fresh accepted Hello
  at `2026-12-04T03:22:22.564274Z`. The other 23 captured container records are
  unchanged. Receipt:
  `nmrnet-repro/tmp/20261204-032207-073834_deployment/logs/installed-source-acceptance.json`.
  All-six composed conformance and the old image-cleanup uncertainty remain open.
- [x] Remove the redundant adapter cleanup gate from known logical failure
  classification. Mol and SECS return their known `AnalysisFailure` while the
  SDK owns handoff and retirement independently. Net `d8cf3dc` classifies only
  directly known refusals retained by its concrete `PreparationRetirementFailed`
  owner; arbitrary groups, cancellation and unknown effects remain operational.
  Its 32 session and three real signed JobService tests pass, including durable
  failure, exact lost-ACK replay and a following Job; the final paired 0.15.3
  rollout now verifies this exact running source. Chef, Magnet and Peak have no
  equivalent adapter gate. SDK regression `8c2633b9` passes all eight maintained
  delivery-execution tests with `TEST_WORKERS=4`: one accepted FAIL, no science or
  preparation replay, claim retention and same-owner cleanup retry. This is an
  executor acceptance proof; SECS supplies the composed durable-queue proof.
  Mol's successful-input retirement before prediction reservation remains intact.
- [x] Complete the qualified 0.15.4 rollout for all six applicable current fw CPU
  deployments. Source, ordinary acquisition, paired images and installed runtime
  acceptance are complete; their existing shared API/native dependency owners
  remain intact. The subsequently authorized shared SDK advance supersedes the
  earlier approval hold. It does not authorize protected GPU science changes or
  qualify a GPU image.
  Chef `d421687` changes only its CPU/provider SDK dependency records; 35 installed
  provider and 12 native-worker tests pass. Normal deployment
  `chefnmr2-repro/tmp/20261204-132114-055679_deployment` accepts both SDK 0.15.4
  roles, zero restarts and Hello `13:21:31.130145Z` after the new provider start.
  SECS `b265379`/`f146f2d` advances its existing API/native authorities; 95 provider
  tests and one real mock-index end-to-end test pass. Normal deployment
  `secs-repro/tmp/20261204-131617-779944_deployment` accepts both SDK 0.15.4 roles,
  zero restarts and Hello `13:16:44.108625Z`, preserving the lifetime/session
  volume identities and other fw containers. This is `localhost-mock-index`,
  not full-index or GPU qualification. Mol, Magnet, Peak and Net completed their
  corresponding 0.15.4 local acceptance earlier that day. No protected scientific
  lock or running GPU service changed. Optional image retirement and the remaining
  all-provider conformance matrix are separate open items.

- [x] Qualify and publish SDK 0.15.6. Source `d76518ef` fixes a mismatch between
  configurable Job text categories and the structured v1 graph's narrower
  PUBLIC/INPUT contract. Both primary and admitted source views now retain useful
  structured facts when text also enables OPERATOR or EXTERNAL. The regression
  first fails on the prior source, then all 31 focused tests pass with four
  workers; an independent audit confirms unchanged source permissions, secret
  redaction and foreign-Job exclusion. The maintained publisher qualified source
  `2e34090b`: 1,399 unit tests with four workers, 18 contract, 352 integration,
  18 rebuilt-contract and 319 native tests pass. All nine release artifacts are
  published; generated immutable package index `3fff46da` is pushed. Normal
  artifact and qualification logs are under `release-artifacts/v0.15.6`.
- [x] Acquire the 0.15.6 host archive normally in all six local checkouts.
  Complete manifest verification and independent archive comparison establish
  exact bytes and modes for all 136 payload files and the common manifest.
  The public archive SHA-256 is
  `bea2f53408767410f0aba3d23370822a4e7e90003faf5c4bbcec8b1da1cf27cf`.
  Source commits: Chef `4ede57b`, Mol `0fe2858`, SECS `97c521c`, Magnet
  `c952ceb9`, Peak `11850a7`, Net `90d7c1e`; all are pushed. All six actual host
  CLI entrypoints pass; Chef's 62 and Mol's 67 maintained operator tests pass
  against the adopted owner. Runtime pins and scientific dependencies did not
  change in this source-only adoption.
  The four ProArt CPU checkouts were subsequently fast-forwarded to those same
  exact Mol/Magnet/Peak/Net commits through canonical GitHub origins over
  `wlp10s0`, with link-specific DNS and socket binding and submodule recursion
  disabled. All four archived verifiers pass and the checkouts are clean.
  The 14-role public identity/image/start/restart/status/health observation was
  exact-equal before and after; no service was restarted for this source update.
- [x] Adopt the 0.15.6 runtime correction in all six current fw CPU deployments
  through regular acquisition, offline builds and maintained deployment owners.
  Installed SDK versions and `diagnostic_reporting.py` hashes match qualified
  source. Each provider has a post-start accepted Hello; all selected roles run
  without GPU grants and have zero early restarts. SECS remains mock-index.
  These are runtime-diagnostic changes; scientific pins and model assets did not
  change. The tests below retain their stated scope rather than asserting a new
  numerical-model qualification.

  | Provider | Qualified runtime source; terminal deployment record | Focused installed proof; accepted Hello (UTC) |
  | --- | --- | --- |
  | Chef | `34be08e4`; `chefnmr2-repro/tmp/20261204-153917-764605_deployment` | 35 provider and 12 binding tests; `15:39:34.617988Z`. |
  | MolDeTr | `b33004b4`; `moldetr-repro/tmp/20261204-155952-115824_deployment` | 11 provider and 82 native tests; `16:00:13.029429Z`. |
  | SECS | `0ee46c69`; `secs-repro/tmp/20261204-152552-480154_deployment` | 95 provider tests and one actual end-to-end case; `15:26:16.531962Z`. |
  | Magnet | `d0898494`; `magnet-deploy/tmp/20261204-160053-411134_deployment` | One source-diagnostic, six analysis-session and six SDK-service cases; `16:01:12.146487Z`. |
  | NMRPeak | `0d55a644`; `nmrpeak-repro/tmp/20261204-154922-147981_deployment` | Ten composition, three diagnostic, eleven retirement and four image-input cases; `15:49:52.998231Z`. |
  | NMRNet | `b7b3ce79`; `nmrnet-repro/tmp/20261204-172628-571561_deployment` | 56 interpreter, 44 process, 32 output/recovery and four actual JobService cases; `17:41:46.156676Z`. |

  Net's three native roles report healthy; the other provider roles above do not
  configure Docker healthchecks. Fresh accepted Hellos are separate evidence.
  Net's finite product guidance now travels as typed PUBLIC evidence, while
  model explanations retain their INPUT/EXTERNAL classification. Text and v1
  graph tests preserve the guidance, original causes and protected explanation
  without disclosing the private model excerpt. The test uses an admitted model
  report; the separate multibyte case exercises the real 2,048-byte rejection
  and correction boundary. No external model replay or live test Job was used.
- [x] Publish Linux-IDMap 0.3.5 and SDK 0.15.7 through their normal release owners.
  The identity owner now repeats exact-token discovery within its existing
  cleanup budget after a timed-out create initially appears absent. It still
  refuses ambiguity, wrong resource identity and unresolved absence; it never
  replays create. The delayed-effect regression fails on the old source. All
  258 Linux-IDMap tests pass with two explicit namespace skips, as do 211
  repository checks and the exact wheel/source-distribution qualification.
  SDK source `c7355d8d` passes 1,399 unit tests with four workers, 18 contract,
  352 integration, 18 rebuilt-contract and 319 native tests. All nine artifacts
  are public; index `96943e98` is pushed. All 156 runtime payload files are
  byte-identical to 0.15.6; this release changes the host identity dependency.
- [x] Adopt the public 0.15.7 host archive normally in all six local provider
  checkouts and the SDK bootstrap. Independent comparison proves all 137 archive
  files, including the manifest, have the qualified bytes and modes. Archive
  SHA-256: `517970cc5097365b7c8b30af4ddc26b8a9400f484209848bad9fbcc5b6926a7b`.
  Provider commits: Chef `d44091d6`, Mol `91f8f1bf`, SECS `d079fbd7`, Magnet
  `c8cfa0be`, Peak `1fd4129b`, Net `f199bbdd`; SDK bootstrap `95e0f5b8`.
  Net's subsequent product-guidance commit is `b7b3ce79`. All are pushed.
  The SDK's three source-maintenance targets now call the released bootstrap
  updater; no alternate lookup remains.
- [x] Complete ProArt's separate 0.15.6 runtime adoption. The four clean CPU
  checkouts have been fast-forwarded to Mol `91f8f1bf`, Magnet `c8cfa0be`, Peak
  `1fd4129b` and Net `b7b3ce79` through GitHub over explicitly bound `wlp10s0`,
  with link-specific DNS. All four 0.15.7 archive verifiers pass. Regular
  per-host acquisition and offline builds completed; each maintained
  `make up DEPLOYMENT=nmr-dapp32-com DOCKER_CONTEXT=science` returned zero.
  Independent readbacks executed on ProArt verify all 14 CPU roles running with
  zero early restarts, no GPU grants, installed SDK 0.15.6 and the qualified
  reporting-module hash. Credentials/configuration and model assets remain
  read-only; role-owned control and scratch volumes remain writable. Net's
  three native healthchecks are healthy; the other roles have no configured
  Docker healthcheck. Shared proxy/outbox remain on their qualified 0.15.5 image.

  | Provider | Terminal ProArt lane record | Focused per-host proof; accepted Hello after new provider start (UTC) |
  | --- | --- | --- |
  | MolDeTr | `moldetr-repro/tmp/20261204-174919-752854_deployment` | 11 provider and 82 native cases; Hello `17:49:37.908529Z`, provider start `17:49:30.158894Z`. |
  | Magnet | `magnet-deploy/tmp/20261204-175645-437299_deployment` | One source-diagnostic, six analysis-session and six SDK-service cases; Hello `17:57:08.106175Z`, provider start `17:56:55.085263Z`. All E01/E02/G01 roles are CPU. |
  | NMRPeak | `nmrpeak-repro/tmp/20261204-180030-446543_deployment` | Ten composition and three diagnostic cases; Hello `18:00:54.314313Z`, provider start `18:00:39.331360Z`. Runtime inputs are from `1fd4129b`; successor `7870554` corrects only the policy-content test fixture. |
  | NMRNet | `nmrnet-repro/tmp/20261204-180310-246047_deployment` | Four actual installed-runtime cases and normal deployment preflight; Hello `18:05:26.781908Z`, provider start `18:03:21.074252Z`. Installed interpreter hash matches `b7b3ce79`; the source regressions above passed on fw. Separate ProArt test-workflow gaps are recorded below. |

  Coordinator before/after public-state observations show the other 11
  persistent science-engine container records unchanged, including the held
  Chef/SECS GPU deployments and shared proxy/outbox. These are read-only
  observations, not hand-edited additions to the terminal lane records. No
  model assets, credentials, volumes or scientific pins were replaced, and no
  external model replay or new live test Job was performed.

  Direct HTTPS host-archive updating still lacks an explicit interface input;
  do not count that path as WLAN-enforced. This source update used canonical
  WLAN-bound Git and verified committed bytes, without transferring a bundle.
- [ ] Repair Net's cold-host test workflow without adding a compatibility path.
  The ProArt repository checker has no successful retained dependency/image
  record. Normal WLAN acquisition and its supported explicit resume both
  received HTTP 502 from a proxy tunnel, at different Debian-package downloads.
  Both failed runs retain partial inputs and confirmed acquisition retirement:
  `tmp/20261204-175405-481021_prepare.failed` and
  `tmp/20261204-180017-933814_prepare.failed`. Do not attribute this to an origin
  Debian response or claim the checker-dependent provider/interpreter/delivery
  tests ran. Their output also lacks a retained detailed proxy cause; the
  existing lane-log item below owns that correction.
- [x] Remove Net's obsolete `test/unit/provider/api-stage` pipeline rather than
  rebuild an unused staging authority. Source `3e1c0647` removes its command,
  helpers and private mounts. Current SDK-consumer configuration tests already
  prove endpoint/key/CA admission, definition changes and exact selected
  material; the two unique total Upload deadline tests now live in that active
  suite. The 20 Upload, 27 configuration and 81 operator-input tests pass on fw.
  ProArt source is synchronized; its checker acquisition failure above remains
  open and is not counted as a test pass.

- [x] Peak's current-Job model reports now reach its terminal text and structured
  diagnostic. Source `0f8be3a` is pushed and deployed locally; actual installed
  source hashes match. The message names `input_interpretation` and says
  “Interpreter reported:” followed by the retained explanation. No separate
  assessment warning is added. The original typed causes remain; credentials
  are redacted before display bounds or private chunking, and another Job's
  claims remain excluded. The SDK remains 0.14.0 for this urgent producer fix.
  Maintained proof: 273 unit tests, then final 19 AnalysisSession and seven
  production-composition tests, including relay-delivered FAIL followed by a
  successful Job. Private report retention remains subject to SDK diagnostic bounds; stderr
  emission can impose a smaller explicit output bound. This does not implement recording.
  Acceptance: `nmrpeak-repro/tmp/20261203-195612-691732_deployment/logs/installed-source-acceptance.json`;
  fresh Hello `19:56:47.0518Z`, zero restarts, other 27 engine records unchanged.
  The historic failed Attempt is not rewritten and its lost explanation is not
  inferred. Sibling producer/correction paths remain open below.
- [x] Make Peak's accepted multiplicity labels visible in the actual submitted
  tools for both HF and CHF. Source `7c376e4` derives the description from the
  existing product validator's vocabulary. The field remains a required string;
  no enum forces substitution and no missing multiplicity is invented as null or
  “unspecified”. Each advertised label passes the corresponding real parser.
  Maintained proof: 275 unit and 126 repository tests; the 11-test actual-emitted-
  tools adapter lane also passed after local checker corrections. Independent
  diff audit is clear. The regular provider-only build and local rollout passed;
  the running source hash matches, accepted Hello is `2026-12-04T01:58:50.207074Z`,
  zero restarts, and all other 26 container records are unchanged, including both
  scientific runners. SDK remains 0.14.0 pending the separate shared-native pin
  approval. Acceptance: `nmrpeak-repro/tmp/20261204-015823-809097_deployment/logs/installed-source-acceptance.json`.
  The successful provider-only build record is
  `nmrpeak-repro/tmp/20261204-015730-960440_build/images.json`.
  The formatter successor `923a9e8` is also built and locally accepted at SDK
  0.14.0. Its exact installed source matches, with zero restarts, fresh Hello
  `2026-12-04T03:24:40.529933Z`, and all other 26 captured container records
  unchanged, including both scientific runners. Receipt:
  `nmrpeak-repro/tmp/20261204-032414-050659_deployment/logs/installed-source-acceptance.json`.
  This closes Peak's vocabulary-discovery defect, not every provider schema gate.
- [x] Apply the existing central cache-GC owner to the local `generic` engine:
  configured `10GB` reserve / `32GB` maximum / `20GB` free-space floor and an
  enabled hourly timer. The immediate guarded native collection exited zero
  and reported 57.86GB reclaimed. No engine restart was performed; scheduled
  collection reads the file now, while native daemon configuration takes effect
  at its next planned restart. Science already had its separate bounded policy.
- [x] Run the existing guarded image-retirement owners on settled clean scopes:
  Magnet removed four obsolete owned images, SECS removed zero, and Peak removed
  19. Model assets, volumes, live and selected image references remain protected.
- [ ] Add one released shared image-retirement owner for Chef/Mol, wire their
  ordinary successful builds to it and prove bounded repeat use. They currently
  have no such lane. Positive ownership must survive run-receipt expiry; do not
  infer it merely from tags or age, duplicate a retirement framework, or extend
  the first cutover into protected CUDA profiles.
- [ ] Resolve Net's unfinished-run cleanup barrier at the actual producer and
  original settlement boundary. Twenty older operations lack retained native
  retirement evidence; age, partial input capture and an empty current container
  census do not establish it. One later qualification has its original retirement
  receipt and terminal test results and can be closed separately. Preserve true
  uncertainty; prevent known pre-dispatch failures from creating this state.
- [x] Verify the repaired formatter on the recent NMR changes. Its owning project
  was left to its active maintainer. All 22 selected Python files now complete
  normally: 20 are formatted and two were already formatted. Syntax and AST
  preservation checks pass, every replacement reports confirmed durability,
  whitespace checks and independent dirty-diff reviews pass. Net `8f03a3c`,
  Magnet `786bcc7b` and Peak `923a9e8` are pushed. The Magnet commit also retains
  the admitted model report as a typed EXTERNAL cause, with nine focused and
  55 full unit tests passing; its composed policy/rollout gate is still open.
  Existing checker findings remain. No retained formatter history was discarded.
- [x] Preserve Magnet model reports and honor the selected operation policy.
  Source `786bcc7b` retains an admitted report as a typed EXTERNAL cause without
  copying its private text into the summary supplied to a successor model.
  The composed regression exposed a second defect: each Session replaced the
  supplied policy with hardcoded defaults. Correction `9705180e` deletes that
  policy helper and binds the SDK's `ReportingSettings.load` to the selected
  provider TOML. Startup and each new Attempt acquire their own snapshot;
  Session, interpreter and calls share the Attempt's exact snapshot. Invalid
  startup policy is reported under the emergency policy without starting the
  application or substituting defaults.
  Six focused tests pass. Four exercise normal success, refusal followed by
  success on the same worker, permitted and default-excluded report text, and
  SDK refusal of a credential-bearing model reply followed by success. These
  use the real local HTTPS/interpreter and SDK service path with the existing
  deterministic G01 scientific fixture. A fifth checks reporting-load failure
  before application startup; the sixth uses fake hosts to check separate
  operation snapshots and readiness. The service fixture's durable
  queue survives close/reopen with both terminal identities; this is relay
  acceptance, not signed terminal HTTP publication or a numerical model gate.
  The full 55 unit and eight script checks also pass, with independent review
  and Ruffer before/after checks and formatting. Canonical Job/model categories
  remain PUBLIC/INPUT; operators explicitly retain EXTERNAL details. The tests
  select EXTERNAL for Job output only when asserting its permitted projection.
  Ordinary offline build and local `up` pass at the unchanged SDK 0.14.0 pin.
  The installed source and configured category sets match; fresh Hello is
  `2026-12-04T03:46:56.905953Z`, restart count is zero, and the other 26 captured
  containers are unchanged, including both scientific runners. Receipt:
  `magnet-deploy/tmp/20261204-034639-704280_deployment/logs/installed-reporting-acceptance.json`.
- [x] Give Net's configured operation policy its actual Attempt owner. Source
  `c398ee4` is pushed and deployed: startup and each new Session use the SDK
  loader on the selected provider TOML. One captured snapshot reaches that
  Session, input preparation and its recovery notices; routine worker logging
  no longer supplies the Job disclosure policy. Namespace thresholds and the
  explicit routine-logging environment override remain intact. The 279 installed
  consumer tests pass, including 44 process tests, 27 configuration tests and
  two runtime-logging tests. The policy regression reads a real temporary TOML,
  changes its operator EXTERNAL selection between Sessions, checks snapshot
  identity and credential exclusion, and rejects malformed subsequent policy.
  Its scheduler is controlled; it is not a new signed terminal-publication test.
  Independent review and Ruffer checks/formatting pass their stated scope;
  existing checker findings remain. All three ordinary offline builds and local
  `up` pass. All four installed roles match the tested source on SDK 0.15.3,
  with zero restarts, three healthy native roles and an accepted Hello at
  `2026-12-04T04:55:34.970275Z`. The other 23 captured container records are
  unchanged; an additional temporary acquisition worker is recorded separately.
  Receipt:
  `nmrnet-repro/tmp/20261204-044517-872159_deployment/logs/installed-reporting-acceptance.json`.
- [x] Apply configured per-Attempt reporting to Peak. Source `f80708b` is pushed
  and locally deployed. The strict provider configuration admits SDK logging and
  diagnostic settings; startup uses emergency reporting until admission succeeds.
  Each new Session and its failure reporter share one snapshot from the selected
  TOML, while process and resident scientific scopes retain their own startup
  snapshot. Namespace WARNING/INFO behavior and Job/model PUBLIC/INPUT defaults
  are unchanged. Ten composition, 278 full unit and 126 repository tests pass,
  with real file-policy reload and same-object failure-reporter checks,
  independent review and Ruffer before/after checks and formatting. Existing
  checker findings remain. The ordinary provider-only build and local `up` pass
  on SDK 0.14.0; installed source and policy match, restart count is zero, and
  Peak's accepted Hello at `2026-12-04T05:23:47.066699Z` follows its new start.
  Both native IDs match the deployment lane's immediate pre-mutation inventory;
  their image IDs and starts also match the earlier 04:56 snapshot. The other
  26 stable engine records match that earlier snapshot. The supplementary immediate global
  observer failed on an absent optional health field; this is not claimed as an
  immediate global comparison and no second rollout was used to repair it.
  Receipt:
  `nmrpeak-repro/tmp/20261204-052319-194341_deployment/logs/installed-reporting-acceptance.json`.
- [x] Reload SECS's selected reporting file for each new Attempt. Source
  `2734da0` is pushed and locally accepted. The native host, service lifecycle
  and CLI failure paths retain the original admitted startup object; Session,
  interpreter and AnalysisCalls share each Attempt's freshly loaded snapshot.
  The 94-test provider suite passes, including real file-policy changes across
  Sessions, exact snapshot identity and invalid-policy refusal without fallback.
  Independent review and Ruffer before/after checks and formatting are complete;
  existing checker findings remain. The ordinary provider-only build and one
  normal `localhost-mock-index` rollout pass. Installed source matches and the
  provider remains SDK 0.15.3, running with zero restarts. Its accepted Hello at
  `2026-12-04T05:34:27.150569Z` follows the new start. The scientific worker's
  identity, image, start and restart count are unchanged, as are all 26 other
  original container records. Native dependencies, scientific worker images and
  model assets are unchanged; this is not full-index qualification. Receipt:
  `secs-repro/tmp/20261204-053403-512539_deployment/logs/provider-freshness-and-container-state.json`.

All six current CPU provider compositions now load the selected reporting file per
Attempt and retain one snapshot across that Attempt's consumers. Chef and Mol's
shared prediction batches separately capture their own operation settings,
because a batch spans Attempts; they do not borrow one participant's snapshot.
This closes the configured-operation ownership slice, not all diagnostic
conformance. Mounted-file replacement and operator refresh semantics remain
part of the separate configuration-layout work; no atomic live-update guarantee
is claimed here.

- [x] Stop Chef from discarding an admitted model problem report. Source
  `c2fa271` retains the explanation as a typed EXTERNAL cause while the SDK's
  successor-model summary stays generic. The existing capture, redaction and
  destination policy owners decide retention and display; no separate report
  carrier or new length limit is introduced. Three normative and 32 adversarial
  provider tests pass on the rebuilt candidate. They distinguish two retained
  explanations, remove configured credentials, check default exclusion without
  losing the type/location, exercise malformed-call correction against the
  actual emitted tool schema, retire interpretation and execute a later valid
  Session. These use the actual product Session/SDK interpreter with controlled
  endpoint and science responses, not signed terminal publication or numerical
  model qualification. Ruffer ran before/after; independent review and the normal
  offline build/local rollout pass. The running handler hash matches, SDK is
  0.15.3, restart count is zero and an accepted Hello at
  `2026-12-04T05:57:46.183699Z` follows its new start. The scientific worker is
  exact and the other 17 previously running containers are unchanged; exited
  containers were outside this comparison. Receipt:
  `chefnmr2-repro/tmp/20261204-055731-055194_deployment/logs/acceptance.json`.

## Quality and completion criteria

The coverage unit is provider × maintained profile/role × responsibility, not
one row per repository. CPU, GPU, test and deployment variants must be classified;
this assessment does not authorize CUDA changes.

For every criterion, completion requires source evidence, actual consumers and
focused behavior proof. Import counts, directory names, dependency pins and
review scores alone do not qualify. Unknown means open, not pass.

| ID | Criterion | Falsifiable completion condition |
|---|---|---|
| Q1 | One owner per responsibility | API identity, Job lifecycle, delivery, transport, process retirement and host artifact lifecycle use the applicable shared owner. Any local equivalent is removed or has a specific duty the owner cannot reproduce. |
| Q2 | Full applicable input integration | SDK owns Upload grants, bounded transfer and byte/resource lifetime; nmr-input owns supported reusable discovery/binding/decoding. Providers own scientific selection and model conversion. Trace a real selected-input path; absence of a decoding duty is explicit N/A. |
| Q3 | Runtime composition | Endpoint capture, retry state, interpreter construction, execution settings and settlement use released composition APIs wherever behavior fits. No duplicated policies or private SDK internals; unsupported behavior has a reproducible upstream limitation. |
| Q4 | Failure and lifetime semantics | Cancellation joins the real owner; retirement uncertainty is retained; accepted outcomes survive cleanup failure; retry does not invent settlement. Known pre-dispatch failures do not create permanent unfinished work. |
| Q5 | Common host workflow | Acquisition, locks, builds, tests and derived artifacts use the same released host machinery, explicit checkout/engine scope and actual output selection. No copied implementation, alternate lookup, stale alias or displaced controller remains on supported paths. |
| Q6 | Common repository contract | Equivalent declarations, orchestration, Compose, deployment config, tests, durable assets and temporary artifacts have consistent locations and entrypoints. Differences are scientific or deployment requirements, not historical accidents. |
| Q7 | Output and cleanup contract | Workflow output is date-first under tmp; Make suggestions consume actual successful outputs; active borrowers are protected; cleanup is bounded and scheduled. Durable model assets are outside disposable retention. |
| Q8 | Configuration and authority | One authority for each input/policy/pin. Runtime configuration stays separate from host build/deployment settings. Credentials are explicit per-provider grants and never reach scientific workers incidentally. |
| Q9 | Release and rollout parity | Every applicable consumer adopts a shared correction, or has an explicit blocker with a closure test. Record Python version, wheel ABI and caller/worker protocol pairing for each maintained role. Track source, built image and running deployment separately; a source pull is not runtime adoption. |
| Q10 | Lean maintainability | Thin provider adapters express real scientific differences. No parallel wrappers, mirrored facts, compatibility machinery or tests that merely reproduce implementation. Shared extraction removes total maintenance, not just moves code. |
| Q11 | Acceptance evidence | Relevant success, malformed input, cancellation, uncertainty, output selection and cleanup boundaries pass focused maintained tests. Independent review inspects the actual diff; unrelated lint and unrun science are explicitly outside claims. |
| Q12 | Ordinary evolution | A shared policy correction or ordinary new profile is implemented at its owner, then exercised across applicable consumers through the established release path; it does not require editing parallel provider implementations. |
| Q13 | Honest completion | Every applicable matrix cell is passed or an inherently different/nonapplicable duty is justified. An unimplemented generic duty or SDK blocker remains open, not an exception that counts as complete. Unknown/uninvestigated cells prevent an unqualified maximal-integration claim. A genuine SDK blocker is deferred work, not a green adoption result. |

## Propagate each improvement through its actual consumers

Assess each correction by responsibility, rather than assuming a fix in one
repository applies everywhere or belongs in the SDK. Use this checklist and its
existing evidence matrix; do not add a second registry or provider framework.

**Repeat this loop for every fix, feature, refactor, dependency upgrade and new
audit/test finding.** Before implementation, inspect sibling consumers and
choose the owning boundary. After integration, revisit applicability and whether
the correction reveals a simpler shared solution or another affected path.
Add the regression at that owner, carry the correction through applicable
consumers, and refresh their source/build/deployment evidence. Continue the same
loop for findings produced by that work; a previous survey is not permanent
proof. An urgent local repair may land first, while its shared follow-through
stays open with a concrete next action. Close a slice when its affected consumers
are proved or its remaining blocker is explicit; keep blocked adoption open in
the broader goal. Raise the common floor through working corrections and
proportionate regressions, without expanding every slice into an unrelated audit.

For every specific improvement, record:

1. **Authoritative owner:** SDK runtime, nmr-input, shared host machinery or a
   provider's scientific/product adapter. Move generic behavior to its existing
   shared owner; keep genuinely different scientific requirements local.
2. **Applicability:** inspect all six providers and each affected maintained role.
   Name its actual callsite and normal test lane, or give an evidenced reason
   the path is absent/nonapplicable. Uninvestigated, blocked and unqualified
   profiles remain open. Include the actual receiving consumers: shared delivery,
   API validators and other protocol readers. Qualify their compatibility before
   activating producers that emit a changed representation; a correct producer
   cannot compensate for an older receiver. An old pin is not scientific
   nonapplicability.
3. **Permanent regression:** place the test in the owning repository's normally
   discovered suite. Shared mechanisms run in installed SDK qualification;
   provider tests exercise the actual Session below its classification boundary.
   Do not replace the provider with a ready-made failure, import another repo's
   private test fixtures, or leave the only proof in an optional manual lane.
4. **Separate adoption proofs:** source commit and acquired release; qualified
   image and installed dependency/caller-worker contract; deployed identity and
   acceptance evidence. A release PASS is not provider adoption, and an image
   build is not deployed behavior. Mark a pending rollout explicitly.

The improvement is complete across consumers only when every affected row has
its proof. SDK publication may precede provider adoption under the existing
release workflow; it must not silently close those consumer rows. Preserve the
regression in routine release/upgrade tests so that a later refactor or pin bump
cannot remove it without failing the relevant contract. Remove displaced copies
in the same cutover instead of leaving parallel implementations to drift.

Current concrete applicability, from bounded active-CPU source inspection:

| Improvement | Owning boundary | Cross-provider result and remaining gate |
|---|---|---|
| Declared interpreter refusal becomes terminal feedback | SDK owns Attempt/retirement/delivery; each binding owns its reviewed outcome classification | All six route reviewed refusals through the shared owners. The [ordered conformance checks](#ordered-completion-checklist) contain the current per-provider evidence and remaining gates. Local durable acceptance is distinct from remote API acknowledgement; component retirement proofs are distinct from service composition. |
| Unknown output-property warning excludes arbitrary input/credential text | Net's local warning; SDK retains ordinary logging/redaction mechanics | Net `b30db43` fixes the reached sink, with 50 maintained tests and a real-formatter RED/GREEN regression. No analogous sink was found in the inspected Chef, Mol, SECS, Magnet or Peak provider-input paths; this is a bounded finding, not a claim about all dependencies. Do not copy the warning patch into five unrelated paths or add a shared warning framework. |
| Scientific constraints and real nullability are visible to models | SDK codecs own structural schema generation; nmr-input owns shared source-selection schemas; providers own model vocabularies | Chef genuinely permits arbitrary multiplicity strings. Mol's codecs express finite choices and nullable archive members; SECS uses nmr-input's selection schema. Magnet's schemas remain role-specific. Peak `7c376e4` advertises its validator-owned vocabulary inline for both offerings. Net `65fbd0a` now advertises its existing printable/nonblank, 2,048-UTF-8-byte report limit from the same fixed bound used by admission and correction; controlled endpoint tests accept 2,048 multibyte bytes and correct 2,049. JSON Schema `maxLength` is deliberately absent because it counts characters. Broader schema/validator coverage remains open; test actual emitted tools rather than imposing Peak's vocabulary elsewhere. |
| Public failure-reader contract survives SDK upgrades | SDK owns the wire-reader API; consumers own their callsites | The long-standing `read_fail_body` contract returns code, message and optional diagnostic. Peak's new composition test uses all three; `a84033e` source-ports the one stale installed scientific-service peer caller to the same contract. No callers were found in the other five maintained trees. The full installed scientific fault branch remains intentionally unrun for this source-only port; no compatibility layer is needed. |
| Typed evidence, source admission, capture bounds and original remote locations survive composition | SDK and nmr-diagnostics | All six selected provider error chains use these shared owners. Repair and release there, then run the affected real-provider chains at their selected installed versions. Isolated SDK tests or matching version numbers cannot close the six consumer proofs. |
| Rejection wrapping preserves authority and retained evidence | SDK diagnostic capture and existing rejection owners | Source commits `5c25b882` and `0daa1df2` close the bounded wrapping, cyclic-capture and delivery-policy slices with 114 selected installed tests. SDK 0.15.1 is published from `4766e12b`, with 1,409 unit, 18 contract, 351 integration, 18 rebuilt-contract and 319 native tests passed. Its immutable package-index revision is `068de9d0`. Chef, Mol and Net now have verified local runtime adoption; SECS, Magnet and Peak remain open for the next shared release. Current-Job source-view transfer is published in the final 0.15.3 correction, with Mol/SECS local adoption proved above; other consumer gates remain open. Each admitted source is projected independently rather than authorizing descendant origins wholesale. |

SDK test execution now warns once when a valid top-level unit run uses one
worker, including the default. `TEST_WORKERS=4` selects parallel execution and
also works with the aggregate `tests` target. Module children and suites without
parallel support remain silent. Commit `3f6ffbbc` was checked through the existing
four runner tests in both default and four-worker modes, plus Make admission
checks. This changes the current test frontdoor, not the already-qualified
0.15.1 runtime or its frozen release source.

## Current stocktake

The matrix below retains the last cross-provider composition baseline, including
its 0.15.6 runtime acceptances. The dated diagnostic rollout at the top of this
note supersedes those runtime versions where explicitly accepted; the six
checked-in host pins remain 0.15.9. Neither snapshot closes the complete cutover
or the responsibility cells still marked for review.

Status: **P** proved in the preceding cutover; **G** concrete gap;
**R** review required; **D** deferred due to an evidenced SDK limitation;
**N/A** no corresponding scientific duty identified.

| Provider | Shared host foundation | Runtime composition | nmr-input duty | Repository structure | Deployment qualification |
|---|---|---|---|---|---|
| Chef | P: archive 0.15.9 | P for SDK InterpreterSettings and captured reporting; R for remaining duties; both current fw CPU roles run SDK 0.15.6 | N/A for current typed/prose boundary | R: closest common Python/Compose pattern with Mol; copies remain | 0.15.6 installed provider/native qualification and fw acceptance proved; separate CUDA profile untouched |
| MolDeTr | P: archive 0.15.9 | P for SDK InterpreterSettings, captured reporting and explicit batch ownership; R for residual duties; fw and ProArt CPU roles run SDK 0.15.6 | P: validated CPU 0.2.5 source-reader/capacity and current-Job diagnostic handoff; GPU review open | R: common pattern with Chef, duplicated modules | fw and ProArt 0.15.6 acceptance proved; real input refusal/durable handoff/following-Job regression `5e490b5`; structural refresh work remains open |
| SECS | P: archive 0.15.9 | P for managed interpreter composition and configured reporting; R for other adapters; fw provider and native SDK 0.15.6 | P: validated CPU 0.2.5 source-reader/capacity and current-Job diagnostic handoff; GPU review open | G/R: extra deployment/tools/config conventions need adjudication | Paired 0.15.6 CPU provider/end-to-end tests and local mock-index rollout proved; not full-index or GPU qualification |
| Magnet | P: archive 0.15.9 | P for managed interpreter composition and configured per-Attempt reporting; R for residual duties; fw and ProArt CPU runtime SDK 0.15.6 | N/A for current typed/prose boundary | G/R: scripts/bootstrap/products layout differs from common pattern | fw and ProArt 0.15.6 acceptance proved; full failure-conformance criteria remain open |
| NMRPeak | P: archive 0.15.9 | P for managed composition, retained-outcome recovery and configured per-Attempt reporting; R for residual duties; fw and ProArt SDK 0.15.6/Python 3.14.10 | N/A for current typed-peak/prose boundary | G/R: scripts/deployment/bootstrap/lock layout differs | fw and ProArt 0.15.6 acceptance proved; earlier six-case science and Transformers applicability evidence retains its original scope |
| NMRNet | P: archive 0.15.9 | P for managed composition, endpoint capture, readiness and configured per-Attempt reporting; R for residual duties; fw and ProArt CPU roles run SDK 0.15.6/Python 3.14.10 | P: shared 0.2.5 immutable ZIP access and selected current-Job rejection views; N/A for spectral transforms | G/R: tools/host/requirements/data layout differs | fw and ProArt 0.15.6 acceptance proved; real interpreter-refusal/durable handoff/following-Job regression `a66feb5`; model roots use canonical data/prepared on both hosts; full conformance remains open |

The host column describes the six local checkouts, all verified on 0.15.9.
Runtime SDK and ProArt adoption are tracked separately above. The initial
0.14.0 archive SHA-256 was
`a6fd5aebe0e43348bac6b132d7d3c774b4dbfa5392132ec8c9b4df73a30879ca`.
All six initial archive-source adoptions were pushed: Chef `8f7bb44`, Mol `12cf921`, SECS
`8f12b084`, Magnet `034bee45`, Peak `a84033e`, Net `b30db43`. Peak's runtime
correction at that point was `1556376`; `a84033e` changed only its installed test peer.
Those initial Peak and Net runtime corrections used SDK 0.14.0. Subsequent
runtime adoptions and their separate acceptance records are tracked above.
Release 0.14.0 passed 1395 unit, 18 contract, 340 integration,
18 rebuilt-package contract and 319 native tests; all nine published artifacts
passed anonymous readback. Numerical version equality does not establish maximal integration.

The [scoped release and rollout receipt](../tmp/20261203-090913-450116_qualification/qualification.json)
links the exact provider images, installed source hashes, focused tests and fresh
accepted Hellos for that earlier scope. Its readback found all 21 then-selected
provider roles running with zero restarts. The shared-proxy cutover below
supersedes that topology. ProArt services and protected CUDA were not changed.
Prior image IDs are unavailable for Chef, Mol and Net, so rollback retention is
not claimed for those rollouts.

Lifecycle health and Hello alone do not prove upstream model connectivity. Mol's
private proxy rejected Docker's only resolver, `127.0.0.11`, under its `eth0`
policy. The local cutover now uses one shared exact-authority CONNECT proxy,
retaining the explicit local API address and normal DNS for the model endpoint.
Its SDK 0.15.0 runtime was published, anonymously verified, regularly acquired and
built before activation. Release qualification passed 1402 unit, 18 contract,
351 integration, 18 rebuilt-package contract and 319 native tests. Installed
deployment tests passed, and both configured destinations passed CONNECT plus
certificate-verified TLS through the same actual Unix route.

At that proxy cutover, all six provider controllers had fresh accepted Hellos
and zero restarts on their qualified SDK 0.14.0 images; all eleven scientific
containers retained their identities, images and start times. The four private
proxies and their unused socket volumes/egress networks were removed. Shared
proxy and outbox ran SDK 0.15.0 and reported healthy. No new numerical
qualification was run, and ProArt was
unchanged. The [scoped acceptance receipt](../tmp/20261203-122244-953051_qualification/qualification.json)
records the release, exact images, route checks and per-provider evidence.

The broader error-propagation contract in
[note 139](139_meaningful_error_propagation.md) also remains
open; the narrower Job-message proposal is preserved unapplied outside the SDK
working tree.

The earlier host archive 0.12.4 was published with SHA-256
`a3a6d99dd36604772657038656dd42a4e439c2646d3d6210073178875942cb31`.
Chef/Mol adopted its shared weights and acquisition helpers through the public
updater and deleted their three local copies; Net's host update also verified.
SECS (`8190701`), Magnet (`56be5ef7`), and Peak (`ebc99aa`) also completed ordinary public updates and independent manifest/diff verification; Net's adoption is `8944963`. All six host source updates are complete, without runtime or ProArt changes. The existing `work.py` and
`operator.sh` bytes are identical across all six checkouts. Host release
selection is independent of the runtime ABI pins above.

Deployment preference: publish qualified shared artifacts first, then consume
them through each repository's regular pinned acquisition/update flow. Do not
substitute locally injected package or host-helper bytes. Where the maintained
provider workflow builds images from committed source and acquired releases
(as NMRNet does), retain that workflow; this preference does not invent a
separate provider-image publication channel. ProArt remains deferred.

### Concrete remaining questions, with source evidence

1. **Copied host implementation remains.** Chef and Mol have byte-identical
   `make/build.py` (26,055 bytes, current source hash verified). Their runtime
   orchestration still overlaps, but is no longer identical: Chef's unnecessary
   no-source capacity probe has been deleted. Mol and SECS retain real source
   capacity duties and provider-owned projections; their request transport now
   belongs to the released shared deployment owner. The local weights, acquisition
   and artifact-fetch copies were removed in favor of released shared owners.
   Classify the remaining duties as shared implementation, generated declaration,
   or thin provider adapter; do not create a second provider framework.
2. **Net interpreter composition is adopted locally.** Current source uses SDK
   InterpreterSettings and managed conversations. Local deployment acceptance is
   recorded below. Provider-owned scientific input policy and bounded parser
   evidence remain local; SDK owns model services, retry timing and retirement.
3. **The managed retirement blocker is fixed.** Released SDK 0.12.3 retries
   unconfirmed cleanup on the same held owner. The preserved Peak regression
   passes in its deployed CPU candidate; local Peak acceptance is recorded
   below. Do not confuse this resolved contract defect with the broader
   profile/structure inventory still open.
4. **Layout convergence is incomplete.** Current roots include `make` in all six,
   but also `scripts` in Magnet/Peak, `tools` in SECS/Peak/Net, `deployment` beside
   `deployments` in SECS/Peak, and several dependency/lock conventions. These are
   census findings, not automatic deletion decisions. Trace live consumers and
   identify equivalent responsibilities before choosing the common location.
5. **Physical deployment parity is intentionally incomplete.** ProArt Net retains
   its old durable asset binds in an explicit deployment overlay. Its services
   were not upgraded by source synchronization. No claim of uniform running
   software or physical asset locations across hosts is justified yet.

6. **Net readiness is adopted and proved.** SDK JobService receives the minimum retry delay from the same captured services
   used for each conversation. The actual `run_provider` consumer proof uses one
   real TLS 429, observes Hello without discovery during cooldown, observes
   resumed signed discovery, and completes a fresh conversation on the same
   captured service. The latest maintained process suite passes 41 tests. No live Job is
   submitted, and this does not substitute for numerical qualification.
7. **Profile coverage is not even yet.** SECS `builds/packages-gpu/pyproject.toml:6`
   and Mol `builds/worker-cuda/pyproject.toml:6` select nmr-input 0.1.0 while
   their CPU/provider paths now use 0.2.5. This is an
   explicit unassessed supported-profile difference, not proof that a version bump
   is safe or necessary. Classify duty, installed ABI and required science proof
   without modifying the protected CUDA scope.

8. **Net input dependency placement is qualified.** Commit `79ff073` removes
   nmr-input from API and prediction images. The geometry image and mixed
   ephemeral test environment declare it explicitly. Shared schemas still import
   the same archive constants; only reader operations load the decoder. Actual
   installed-image absence, native ZIP reading and local rollout are proved below.

Managed interpreter adoption is already present in Chef/Mol
`containers/provider/main.py` (the displaced local interpreter modules are deleted), SECS `src/secs_inference/provider/main.py`,
and Magnet `magnet_provider/provider_process.py`. The remaining comparison must
credit those integrations rather than treating all runtime composition as absent.

## Maintained-profile responsibility inventory

The five-provider source census is retained in
`magnet-deploy/tmp/20261203-001927-596621_assessment/outputs/profile-duties.md`.
Its version observations describe that assessment time; the current stocktake
above supersedes those versions. It separates provider, CPU/CUDA scientific,
benchmark, installer and test duties. The following fills the Net part from
current source at `db808e7` (docs successor `956fb0a`); these are applicability and owner findings, not new
scientific qualification results.

| Net maintained profile / role | Applicable owner and consumer | Qualification and remaining boundary |
|---|---|---|
| `provider` / API provider | `nmrnet_provider/process.py` composes SDK ProviderClients, JobService, ProviderLifetime and recovery; `session.py` implements scientific AnalysisSession outcomes. `config.py` uses shared descriptor and endpoint-material capture; `runtime.py` retains captured InterpreterSettings across Jobs. | Installed/local SDK 0.12.7 and dependency-placement acceptance is `tmp/20261203-014932-172394_qualification`. The provider owns scientific input interpretation and bounded evidence; that is not a replacement API lifecycle. |
| Shared API/model proxy | The SDK shared deployment now owns one configured transport for all six providers. Net's captured endpoint factories, API and Upload store bind to the same shared socket; signing credentials remain in the provider. | Qualified SDK 0.15.0 runtime with actual CONNECT/TLS health for both destinations. The former Net `interpreter` proxy container, private socket volume and egress network are removed; this is transport, not a scientific interpreter or Upload decoder. |
| `provider` / uploaded input | `runtime.py::new_input_preparation` creates SDK JobUploads with explicit API/store transport and recovery. `input_preparation.py` retains selected verified bytes and passes them to the geometry reader. There, `source_contribution.py` calls `upload_archive.py`, whose nmr-input SnapshotAccess/SourceRef enumerates and reads ZIP members. | The actual nmr-input 0.2.5 consumer is the geometry reader, not the API process; tests include `test_nmrnet_upload_session.py`. Native geometry conversion remains local scientific work. No spectral calibration/decoding duty equivalent to Mol/SECS exists. |
| `worker-cpu` / prediction | `worker_main.py` invokes SDK runner and process_worker; `runtime.py::open_prediction` uses ExecutionSettings.open_process_call. `PredictionContribution` owns NMRNet inference. `compose/inference.yaml` mounts weights/checkpoints read-only. | Python 3.14.10, native SDK 0.12.7; inference scientific lock is separate. Resident prediction uses owner-session lifetime, not the reader operation timeout. Numerical evidence remains the recorded CPU reference qualification, not this source census. |
| `geometry` / reader and SMILES | One separately locked RDKit image serves two independent native lifetimes. `source_call.py` delegates calls/retirement to SDK ExecutionSettings; `source_contribution.py` owns geometry parsing and conformer generation; its reader path uses nmr-input for archive access. | Two roles are not two dependency profiles. Each has its own socket, scratch, operation budget and healthcheck. No signing/Hello duty in these workers; copied package presence alone does not establish an API duty. |
| `checker` / contained tests | `containers/checker/Dockerfile`, `tools/container.sh` and `tools/checker.sh` consume pinned dependencies and the released acquisition/native/retention owners. Test source and explicit lane grants remain local. | Checker is a development image, not a provider offering. SDK integration tests acquire their declared test-support dependencies; a checker source pin is not proof of a current installed runtime. Native-image subset selection is qualified separately below. |
| wheelhouse `inference`, `preparation`, `provider-core` | `tools/wheelhouse.sh` selects declarations for CPU prediction, geometry and provider respectively; SDK acquisition owns the contained worker. | These are build-and-test pool preparations: the provider and inference aggregates include nmr-input for the maintained mixed test environment (`provider_test_environment.py`), not their runtime images. Keeping one preparation avoids a second test-only lock/acquisition path; installed provider/prediction images exclude nmr-input. This is a documented pool superset, not an unused runtime dependency. |
| wheelhouse `provider-support`, `shared-tool`, lock/compiler utilities | Pinned build/test tools, consumed by repository acquisition and test workflows. Wheelhouse owns resolution/hash/ABI checks; host SDK owns worker retirement. | Tool selections are not provider runtime images. Do not add runtime SDK/input packages only to equalize versions. |
| baseline preparation/run and parity | `tools/baseline.sh` plus `make/baseline_outputs.py` select a successful preparation once and snapshot it under the run lock; worker-cpu executes scientific preparation/comparisons. | Scientific oracle and thresholds remain local. Current host acceptance does not rerun full numerical science; use the separately recorded CPU reference qualification. |
| weights/archive download/check/inspect/extract | `tools/container.sh` delegates worker lifetime to SDK acquisition; `tools/artifacts.py` owns fixed archive membership, integrity and extraction. | Installed `data/prepared` payloads are durable scientific inputs; captured workflow inputs/logs have bounded retention. Not an additional API offering. |
| image build / Wheelhouse report | Net Bash callers capture committed source and actual IID output; SDK native/work owners handle client lifetime and receipts. | `prepare_streamed_inputs` still used a raw Docker report worker when this census ran. Its cutover to acquisition ownership is active; no completion claim yet. |
| `nmr-localhost` and `nmr-dapp32-com` deployment selections | `make/deploy.sh` and pure `make/deployment.py` supply domain admission and Compose arguments to the released host deployment owner; the two overlays select the same CPU families with host-specific grants. | Net local acceptance is recorded in SDK `tmp/20261203-021524-666759_qualification/qualification.json`. PA retains its explicit old asset binds and services; no PA or GPU qualification is implied. |

Inventory coverage is still open: the combined cells must be checked against each
maintained entrypoint and linked to its current installed evidence. Protected
Chef/Mol/SECS GPU incompatibilities remain actual gaps, not justified N/A cells.

### Operator contract review, 2026-12-03

Independent read-only comparison of all six Make front doors found justified
product differences: Chef/Mol expose four dependency/build profiles; SECS separates
provider, native and scientific package layers; Magnet exposes separate provider
variants and E01/E02/G01 products; Peak separates HF/CHF and its benchmark; Net
separates provider, geometry, prediction and checker. Common target aliases or a
second cross-repository profile registry would not remove an owner.

The shared contract is input declaration, lock/acquisition, offline build,
deployment admission, tests and bounded cleanup, with explicit selected outputs
and truthful failure state. The remaining evolution check is whether each
selectable profile reaches exactly one owning declaration and its actual image,
test and deployment consumers. An ordinary profile addition must expose accidental
duplicate inventories without treating those distinct consumers as duplicates.

Deployment lifetime now has one released owner in host archive 0.12.8.
Net `db808e7` delegates the lease, probe joins, provider retirement and Compose
mutations to it; its local Python runtime retains only read-only config/status/logs.
The five peer adapters are locally accepted against the same released owner.
The prior Mol pilot `4b2a727` established the effect sequence, and its copied shell
implementation is being removed during this adoption. Source adoption and local
acceptance are proved for all six; four remote pushes remain approval-blocked.

The no-receipt native handoff conservatively retains uncertainty. Net's four-role
configuration checks and Peak's exact image-input admission remain required;
provider adapters own these domain projections, while the fixed lifecycle stays
in the archive. The remaining Chef/Mol build owner has the original Python
subprocess boundary and is being assessed separately; moving that code unchanged
would centralize rather than fix its cancellation gap.

## Target structural contract

Use one existing shared owner and thin adapters, not a new provider framework.
The candidate common map is: `make/` for host orchestration and the pinned shared
archive; `compose/` for service grants; `deployments/<name>/` for selected host
configuration; one agreed build/dependency declaration convention; provider/model
packages for scientific code; `tests/` with consistent maintained Make lanes;
`data/` or an explicitly declared external volume for durable scientific assets;
`tmp/<UTC-date>-<unique>_<operation>/` for workflow output.

This is a contract to adjudicate against actual consumers, not a blanket rename
order. Scientific packages, upstream checkouts, model formats and genuinely
separate Magnet products need not share names or internal organization.

## Ordered completion checklist

Immediate priority: provider refusal containment and useful terminal feedback,
then the shared diagnostic corrections that unblock their consumers. Run
independent implementation proposals and regression work in parallel. Recording
is parked behind these repairs. Its SDK/provider contract must keep it entirely
background-only; any future API opt-in/out role remains undecided. Configuration
layout and remaining structural cleanup must not delay these failure-path repairs.

- [ ] Prove robust failure handling across all six providers. A declared input
      or interpretation refusal produces an acknowledged terminal Attempt report
      with its original explanation retained under the appropriate policy; it
      does not escape the session, restart the provider or strand the Attempt.
      Use the user-reported Peak “Vanillin — For the paper … #3” incident as a
      regression: the model reported a problem at 2026-12-03 15:51:24 UTC,
      `InterpreterUnavailable` escaped `prepare()`, and the reported restart
      left the Attempt `in_progress` without scientific inference starting.
      These incident timings/state come from the user report; this checklist
      does not claim a fresh live readback or establish the model's exact reason.
      Check the declared refusal, endpoint exhaustion and pre-science deadline
      paths for every provider, using the existing SDK outcome and retirement
      owners. Assert terminal delivery and a following Job in the same provider
      process, not only a caught exception. Preserve cancellation and unresolved
      execution/cleanup semantics rather than blanket-catching every failure.
      Missing multiplicities remain missing; successful analysis by a different
      provider does not authorize invented scientific input for Peak.
      Peak's producer gap is closed in `37466ff`: `InterpreterUnavailable`
      now uses the existing `DiagnosticError` owner to classify its closed
      condition PUBLIC and attempted endpoint IDs OPERATOR. Its concrete class,
      attributes and original cause remain; the early-rendered string and
      duplicate Session reason fact are removed. No disclosure default changes.
      The real Session regression first fails all four reason cases on the old
      producer, then passes: default and EXTERNAL-enabled Job text retain the
      condition, interpretation step and no-generation consequence; structured
      Job diagnostics retain permitted facts; endpoint IDs and credentials remain
      excluded. Explicit EXTERNAL permission still admits redacted native-cause
      text in the textual view. Operator evidence retains the endpoint and cause.
      All 280 maintained unit tests pass in
      `nmrpeak-repro/tmp/20261205-005600-438524_test/logs/tests.log`; two independent
      actual-diff reviews are clear, and Ruffer checker/formatter ran before and
      after the hot-code edits, leaving unrelated findings. Current producers
      are prompt-unavailable, input-rejected and endpoints-exhausted; the deadline
      enum has no current raise site. Constructor coverage does not establish
      endpoint/deadline terminal-delivery and next-Job conformance for every case.
      Normal provider-only builds and `up` pass on fw and ProArt; ProArt fetches
      over WLAN and builds independently. Both running providers use SDK 0.15.6
      and interpreter source SHA-256 `a91af577b1e157e52dcac2254fb0e7686aa89b796131794ff787e198dbf601ba`.
      Fresh accepted Hellos are `2026-12-05T01:12:14.199624Z` (fw) and
      `2026-12-05T01:13:03.613816Z` (ProArt), after their respective new starts;
      both providers have zero restarts. The other 26 fw and 24 ProArt public
      container records, including both scientific runners, are exactly unchanged.
      Lane-owned deployment receipts are
      `nmrpeak-repro/tmp/20261205-011148-245270_deployment/deployment.json` (fw) and
      `nmrpeak-repro/tmp/20261205-011237-681419_deployment/deployment.json` (ProArt).
      The already-proved stage and declared model-report path remain intact;
      the broader all-provider conformance gate remains open.
- [ ] Require the same failure-conformance contract in all six existing provider
      test lanes and in shared SDK release qualification. Exercise the actual
      provider Session and its classification boundary, rather than injecting a
      ready-made `AnalysisFailure` above it. Prove START, declared refusal,
      terminal delivery and a following Job, plus cancellation, uncertain
      settlement, meaningful diagnostics and credential/foreign-Job controls.
      Reuse existing signed-API, durable-relay and provider fixtures. Distinguish
      local durable queue acceptance from actual API publication acknowledgement.
      API acknowledgement is a separate delivery proof, not a prerequisite for
      the next Job; preserve the existing verified relay-acknowledgement release.
      Keep SDK operational-failure transparency tests: a shared blanket
      `except Exception -> FAIL` would fabricate settled outcomes. Record each
      provider's source, installed SDK and test result in the maintained-profile
      matrix; passing one provider or only the shared SDK is insufficient.
      Parallel source audit on 2026-12-04, without rerunning these service cases:
      Chef's actual declared report reaches JobService, local acknowledgement
      and the following typed Job. Follow-up `81f43ef` now reopens the queue and
      checks exact persisted FAIL/COMPLETE identities, typed model-report causes
      and the permitted explanation. This one test explicitly adds EXTERNAL to
      Job text while preserving its other settings; production diagnostics retain
      SDK defaults, and the structured Job diagnostic still excludes EXTERNAL.
      All three normative and 36 adversarial installed-provider tests pass.
      Its normal lane is currently stdout-only; durable lane-owned test logs
      remain an open requirement. No signing material appears in this fixture's
      persisted body; this is not a credential-bearing model-reply or foreign-Job test.
      Mol follow-up `eedd948` extends the same composed fixture to reader refusal,
      actual `report_interpretation_problem` and a successful third Job. Both
      local FAIL acceptances precede the next START; three Attempts and input
      fingerprints stay distinct. The original reader payload is still reread
      after queue reopen, with its 4.0/3.0 ppm facts. The model-report payload is
      checked at durable acceptance and matched to reopened inventory by exact
      Attempt, body hash and length; it is not separately reread from SQLite.
      Its typed cause and permitted text survive, while the structured view and
      following model context exclude that private report. The report diagnostic
      also excludes the preceding Job's reader error. Endpoint retirement is now
      actually observed, all input owners retire, and only the final Job reaches
      the prediction stand-in. The maintained adversarial lane passes 46 tests;
      that lane is stdout-only, so its durable-log gap remains open.
      SECS `02312a9` adds the explicit-policy explanation and typed-report checks
      to actual interpreter refusal, native eight-molecule mock-index search,
      lost-acknowledgement replay and reopened local storage. The same captured
      FAIL bytes are reread after reopen. Its one maintained provider/e2e test
      passes, with stdout/stderr and test-container removal logs retained under
      `secs-repro/tmp/20261205-000803-685461_test`. Both test-only changes were
      pushed and fast-forwarded on ProArt through WLAN Git; the user's SECS
      submodule HEAD, index/worktree diff hashes and Git status were verified
      unchanged. No provider
      runtime, scientific dependency, model asset or deployment policy changed.
      EXTERNAL was enabled only for each test's Job text; structured diagnostics
      remain PUBLIC/INPUT. The SECS fixture still emits repeated missing-TLS-
      close-notify warnings despite confirmed local socket closure; fix its
      protocol shutdown rather than suppressing the shared retirement checks.
      Magnet composes local TLS,
      real ProviderAPI and child SDK runner with persisted FAIL then COMPLETE;
      science remains a controlled stand-in. Peak `c6a001b` replaces its API
      transport fake with the existing local TLS peer and real SDK
      `ProviderAPI`/`HttpTransport`, preserving the actual Session, interpreter
      history and local delivery. Both Jobs are in the initial feed; local FAIL
      acceptance precedes the next START, with no science markers at refusal.
      Each Job has one input read. The API and publisher clients retire, and
      reopening the queue yields the exact accepted FAIL bytes, typed cause and
      permitted explanation. Signature headers and POST content digests are
      observed; the peer does not cryptographically verify them. All 280 unit
      tests pass in `nmrpeak-repro/tmp/20261205-015947-300084_test/logs/tests.log`.
      Independent reviews are clear, and Ruffer ran before and after; unrelated
      findings remain. The displaced API client/transport fake is deleted while
      the installed scientific fixture keeps its pure wire-state responder.
      ProArt fast-forwarded this test-only source through WLAN Git; no runtime
      image or service changes. This is local queue acceptance, not a remote API
      terminal acknowledgement, and science remains a controlled stand-in.
      Net composes actual preparation/interpreter refusal,
      local storage/replay and a following Job, with a separate configured-key
      rejection; foreign-Job facts remain unproved at this complete boundary.
      The shared SDK's existing default `test_job_service.py` module now includes
      `test_preparation_fail_acceptance_precedes_next_start_and_complete`.
      It withholds the first typed preparation FAIL's local ACK and requires a
      subsequent actual capacity rejection before allowing that ACK; only then
      may the second Job START and COMPLETE. The existing unresolved-science
      control now requires one specific retained, shutdown-ready claim that still
      owns the Job, as well as no FAIL and one scientific execution; an empty
      owner list cannot satisfy it. The maintained focused SDK command with `TEST_WORKERS=4` passes
      all 29 module tests. Independent audits accepted the owner-observed barrier
      correction; Ruffer checker/formatter ran before and after. This SDK delivery
      port is in-memory: it proves local-ACK sequencing, not SQLite durability or
      remote publication. This historical run did not retain a durable test log;
      source `24059a8a` subsequently adds automatic dated logs to normal SDK test
      lanes, with its exact evidence recorded below. This test-only change needs no runtime SDK
      release or provider activation; full release qualification remains separate.
      Existing deadline, cancellation and uncertain-cleanup component proofs must
      not be relabelled as full service proofs. A known logical FAIL may be
      durably accepted while the original cleanup claim remains held; unknown
      outcomes must not acquire a fabricated FAIL. None of these fixtures proves
      production API database acknowledgement.
      Net's competing-deadline cancellation defect is closed in `e96d960`.
      A held-cleanup regression reproduces the exact original symptom: the real
      TLS endpoint has failed with 503, its ManagedInterpreter wrapper is joining
      retirement, and Net's selection deadline cancels that wrapper. The SDK
      correctly retains both the prior model fault and this observer interruption;
      splitting out the expected model fault had left the cancellation-only
      remainder seen in the earlier flaky test. Net now passes a private,
      per-preparation identity through `Task.cancel(msg=...)`. Only after its own
      selection deadline expires and retirement succeeds does it exclude that
      exact cause-free stop from the independent-fault view. The original chooser
      failure graph is unchanged. Direct and grouped foreign cancellations remain
      operational, and even a matching stop remains when it carries an independent
      cleanup cause. No shared SDK cancellation policy changed. The other five
      providers have no equivalent caller-owned cancel-and-reclassify boundary;
      they forward their relevant deadlines to the existing SDK owners.
      The deterministic test fails on the old source; all 61 interpreter/
      preparation tests and four signed JobService/durable-delivery tests now
      pass, including the original competing-deadline case and failed-retirement
      controls. Their lane records are respectively
      `nmrnet-repro/tmp/20261205-025148-145706_test` and
      `nmrnet-repro/tmp/20261205-025255-894797_test`. These result files record
      success but still lack the counts and worker stdout; the counts above come
      from the maintained commands' output. Ruffer checker/formatter ran before
      and after; unrelated findings remain. Two independent final audits are clear.
      Normal provider-only builds and `up` pass on fw and ProArt, with ProArt
      acquiring source over WLAN and building independently. Both running
      controllers use SDK 0.15.6 and preparation source SHA-256
      `80ff7920e3d41410350fd2eff5b82866e127f9faf2b0e980ab5411ba67510cbc`.
      Fresh accepted Hellos are `2026-12-05T02:57:07.893628Z` (fw) and
      `2026-12-05T02:57:54.342364Z` (ProArt), after their new starts; both providers
      have zero restarts. The other 26 fw and 24 ProArt public container records,
      including all native workers, are exactly unchanged. Lane-owned deployment
      receipts are `nmrnet-repro/tmp/20261205-025553-559723_deployment` (fw) and
      `nmrnet-repro/tmp/20261205-025638-855084_deployment` (ProArt).
      The old fw `20261202-125845-014167_test.in-progress` still correctly blocks
      image pruning; no images were removed or settlement fabricated. ProArt's
      existing noninteractive `PS1` warning also remains an open command-boundary
      issue. This correction does not prove every provider's endpoint/deadline
      terminal-delivery and next-Job cases.
      Net `4da37da` adds a controlled complementary case: after the second TLS
      endpoint receives its request, only the selection deadline can expire;
      its HTTP/model limits are later. It confirms original-owner settlement,
      retained endpoint evidence and no science/replay. The maintained command's
      output reports 58 passing interpreter/preparation tests. The result at
      `nmrnet-repro/tmp/20261204-232646-375206_test` records success, but does not
      retain that count or worker stdout; that lane-logging gap remains open.
      That selection-first test and the original independent-failure controls are
      unchanged. The generic SDK helper receives no outer-owner stop identity
      and must not recursively discard arbitrary cancellations.
- [ ] Complete the cross-provider proof that advertised scientific tool constraints
      come from their actual validator definitions. Peak's specific defect is
      already fixed in `7c376e4`: its required string field describes the complete
      product-owned vocabulary inline, while preserving faithful transcription
      and the problem-report route for missing or unsupported source labels.
      The actual HF/CHF tool-payload regression checks every advertised label
      against the real parser and keeps the field free of an enum that would
      force source substitution. The current 11 shared-adapter and 13 input-
      interpreter tests pass; the running fw provider's installed schema-owner
      hash matches the checkout. The corresponding all-provider matrix remains
      open; do not reimplement Peak's completed correction.
      Net `65fbd0a` closes its report-limit guidance gap with 57 maintained
      interpreter/preparation tests, including actual tool-payload and exact
      multibyte boundaries. Evidence is `nmrnet-repro/tmp/20261204-224509-588556_test`;
      the preceding `.failed` test record remains intact. Ruffer checker and
      formatter ran before and after; the interpreter's findings fell from
      165 to 162, with unrelated baseline findings retained.
      Normal provider-only builds and deployments are accepted on fw
      (`tmp/20261204-225534-225795_deployment`) and ProArt
      (`tmp/20261204-225806-553811_deployment`). The installed interpreter SHA-256
      is `5a8ec768c374c4f299ef83c0ea1e67355df42ca62175e7f9e7e46a8475fe229c`
      on both, with SDK 0.15.6. Their new provider images are respectively
      `10418c18c36a774e941345233bf52c597f010991fd85042a3810bd6de96d8601`
      and `6667d4277257f943a8de3eb07c1a062389b2dcea47240f7cad3b58c0c05e0ce8`.
      Accepted Hellos at `22:56:49.187584Z` and `22:59:19.675353Z` follow starts
      at `22:55:43Z` and `22:58:14Z`; both run with zero restarts. Only the Net
      provider changed among 27 fw and 25 ProArt public container records.
      Scientific worker identities/images/starts remain unchanged. ProArt fetched
      through WLAN and built locally; no source, image or cache bundle was sent.
      fw's post-build image retirement still refuses the previously recorded
      unfinished `20261202-125845-014167_test.in-progress`; no bypass or image
      removal was used. This is separate from the successful build/deployment.
      Represent genuinely allowed absence as Python `None` and JSON `null`, not string
      sentinels such as `"null"` or `"unspecified"`. Required scientific fields
      remain required; broader input optionality needs a real scientific contract.
      Extend this schema/validator check to the other applicable provider tools.
- [x] Separate completed host cutover from the broader maximal-integration claim.
- [x] Define falsifiable quality criteria, evidence rules and honest status labels.
- [x] Confirm identical released host pins across all six checkouts.
- [ ] Finish a six-provider, all-maintained-profile responsibility matrix: owner, local adapter, consumer,
      available released replacement, evidence and exception for every shared duty.
      Each exception must name its owner, affected profiles, exact missing behavior
      and the test or release condition that closes it.
- [ ] Correct stale active documentation (including Net note 028 lifetime status)
      while preserving historical evidence; document source/runtime state clearly.
      Net note 028 is corrected with current local acceptance; the six-repo
      documentation census remains open.
- [x] Adjudicate Net/Peak interpreter and readiness differences against SDK behavior.
      Current provider compositions use the released SDK owners; Net prose-only
      admission and Peak mixed-input admission have separate qualified tests.
      Protected GPU compatibility remains open in the maintained-profile matrix.
- [x] Resolve the shared retirement-recovery limitation with its SDK owner and
      adopt the qualified composition API in all six current local provider roles.
      Peak retains its accepted-result, single-validation and same-owner cleanup
      retry regression. This does not qualify the protected GPU role pairs.
- [ ] Classify copied runtime/capacity/build code; consolidate genuinely generic
      behavior in the existing released owner and remove the consumer copies.
      Chef `9e8db46` and Mol `cdd9bc2` close the online Wheelhouse receipt gap:
      every call forwards a fresh retained SDK retirement receipt. A nonzero
      return publishes a failed run only with exact operator-owned evidence;
      absent, malformed, linked or nonregular receipts keep inputs protected.
      A Python `KeyboardInterrupt` does not publish either. A returned status 143
      does not determine retirement by itself.
      Regressions prove original status, no earlier-call receipt reuse, bounded
      FIFO refusal and preservation of both process/publication failures.
      Chef's 62 and Mol's 67 maintained operator tests pass, including after
      host archive adoption. Ruffer ran before and after; hot names, annotations,
      callback binding and formatting improved, while unrelated findings remain.
      Generic Build consolidation, outer Python cancellation ownership and the
      separate direct ANTLR acquisition callers remain open. Historical unfinished
      runs were not relabelled from this new evidence path.
- [ ] Agree one minimal structural/Make contract from current best practice;
      map each equivalent responsibility to it and justify scientific exceptions.
      The ProArt Net cutover exposed an operator recovery gap: normal down left
      two obsolete same-project CONNECT proxies, which then blocked provider-
      absent admission. Both were independently identified as stateless routes,
      not scientific workers or outcome queues. Exact supervised SIGTERM stopped
      them with status 143. A scientific provider's zero-exit retirement contract
      must not be copied onto those route processes. Normal owners should support
      retiring such explicitly identified displaced services without requiring
      ad hoc cleanup or weakening uncertainty checks for real workers.
- [ ] Converge equivalent runtime-configuration layout and mount semantics,
      completing the remaining profile/consumer census after the Chef/Mol CPU
      correction above. Those three CPU deployments now use
      `deployments/<name>/config/provider.toml`. Use one configuration home
      and read-only directory binding for equivalent roles, with credentials
      granted separately. Update Make selection, Compose, preflight, readers and
      tests together; remove displaced paths without aliases or dual lookup.
      Prove that atomic replacement reaches the next settings snapshot while an
      active operation retains its captured policy. Preserve explicit restart
      requirements for startup-only settings, and use the same file-admission
      rules in preflight and runtime. Check every maintained deployment variant;
      unresolved layout drift or refresh behavior remains open.
- [ ] Make terminal run records read-only through the shared publication owner.
      Active runs retain writable private scratch; completed and failed records
      must finish all producer writes before publication. Strip write bits
      without broadening existing read/execute permissions, and keep the normal
      retention owner able to remove expired records. Cover publication failure,
      symlinks, mapped ownership and cleanup in maintained tests before adoption;
      do not apply blanket permissions to active `tmp` trees. Read-only modes
      prevent accidental edits, not a same-user owner deliberately replacing
      files or writing through an already-open descriptor. Coordinator readbacks
      belong in explicitly authored source notes; never fabricate supplemental
      JSON inside a completed lane record. The hand-written deployment
      supplements from the current rollout were removed; original lane files
      remain unchanged.
- [ ] Make durable logging an automatic responsibility of maintained lanes,
      starting with SDK `delivery/deployment/{down,proxy/restart,up}` after the
      active local proxy rollout. Inventory release, acquisition, build, test and
      deployment counterparts across all six repositories. A normal Make command
      must create and report its dated log record through the existing shared
      run/retention owner, without caller-written `>`, `tee`, log paths or one-off
      wrappers. Keep output visible while running; preserve the command's actual
      exit status, cancellation and retirement truth, privacy and bounded cleanup.
      Explicit artifact destinations remain separate from automatic log capture.
      Completion requires maintained success, pre-dispatch refusal, command
      failure and interruption tests, plus adoption by every applicable consumer;
      missing coverage stays open.
      The current correction exposed concrete test-lane gaps. SDK installed
      test and repository/quality lanes now retain output automatically through
      their existing exact-container operation owner. Live attached stdout and
      stderr remain separate; the owner retrieves private engine logs before
      removing that worker. Engine rotation is 8 MiB/one file, collected files
      are limited to 16 MiB each, and records explicitly distinguish capture
      status from command status. Successful retrieval is not a full-transcript
      claim; older output and unflushed interrupted-worker buffers may be lost.
      The existing force-removal policy remains unchanged. Ten new contained
      cases pass, covering success, refusal, combined command/capture failure,
      real file-size overflow, caller TERM, cleanup residue, and handled unknown
      create followed by retry. Fifteen existing operation and four ordered
      retirement cases also pass. The actual installed SDK unit lane passes
      four parallel-runner tests with `TEST_WORKERS=4` and retains its setup and
      test output. Exact final records, including private channel logs:
      `tmp/20261205-033020-025755_test` and
      `tmp/20261205-032628-570878_test`. Ruffer checker and formatter ran before
      and after Python edits; relevant structure, annotations and naming were
      corrected, with conventional/unreviewed findings left explicit. Independent
      review caught and corrected a second-dispatch path that could overwrite
      an uncertain create; the fix reuses the existing creation counter.
      This is SDK host-test infrastructure only; it changes no runtime package
      or public host archive and needs no provider release or activation.
      SECS `test/provider` remains stdout-only. Net's dated test record retains
      status and retirement but no worker-output log; Chef/Mol raw test callers
      also remain open. These are not durable-log proofs. Fix their existing
      lane owners; caller-written redirection or qualification wrappers are not
      the remedy. The broad item remains open until applicable consumers and
      failure/interruption evidence converge.
      Deployment snapshot source `4b4bd8c4` now records one selected-project
      before/after schema under the existing lane's logs, uses the before
      observation for admission and retains partial readbacks separately.
      Seventeen maintained lifecycle tests and nine extracted-bundle tests pass,
      including preserved Compose success when later inspection fails. The
      exact template also reads real health-present/absent containers correctly.
      The earlier host-only 0.15.4 preparation on `4824007c` was parked. The
      functional diagnostic correction then received fresh qualification on
      `f8f9caf1`: 1421 unit, 18 contract, 352 integration, 18 rebuilt-package
      contract and 319 native tests passed. Release 0.15.4 is now public through
      the maintained publisher; immutable package-page commit `454facc1` is
      pushed. Regular provider acquisition and source/build/runtime adoption are
      in progress. The normal preparation output is
      `nmr-provider-tools/release-artifacts/v0.15.4-f8f9caf1/`. This does not close
      SDK/SECS streamed-test output or Net's missing worker logs.
- [ ] Repair propagation of permitted current-Job input facts to both correction
      feedback and final Job output, following [note 139](139_meaningful_error_propagation.md).
      Reproduce the MolDeTr `InputArgumentsError` chain through the real worker,
      `ToolRejected`, `InterpretationFailed`, `AnalysisFailure` and delivery.
      Use the existing verified Job/call/participant ownership; a missing origin
      on the outer wrapper must not hide the user's own numerical input facts.
      Tests must assert useful type, step and exact values at both sinks, while
      excluding another Job's data and credentials. Cover wrappers, groups,
      transport and shared batches in maintained lanes. Preserve rejection of
      invalid or unspecified regions; displaying zeros is not a calibration fix.
      Review these composed contracts before the final full release gate;
      isolated renderer tests and aggregate passing counts are insufficient.
- [ ] Repair the adjacent diagnostic defects grouped in [note 139](139_meaningful_error_propagation.md):
      wrapper-dependent disclosure authority, lost nested retained snapshots,
      ordinary remote type/location loss, early string conversion, discarded
      model explanations or scientific measurements, and inconsistent location
      filtering. Prevent long summaries from crowding all useful diagnostics out
      of the bounded Job message. Use existing evidence and ownership paths;
      remove lossy adapters.
      Prove the real consumer chains under permitted and excluded categories,
      with same-Job values useful and foreign-Job data and credentials excluded.
      The source audit is not an executed reproduction or an observed live leak.
- [ ] Close the extended source-audit findings in note 139: silent note reduction,
      incompatible capture/codec literal limits, late activation or ignored
      namespace settings in delivery reporting, raw output-property names in
      logs, lost SECS empty-result evidence, uncontained CLI reporting failures,
      and Peak event-reporting failures with no observing owner. Decide the
      returned-versus-raised shared-batch retention contract explicitly; it is
      not an established disclosure. Preserve settled resource facts when
      reporting historical cleanup errors.
      The capture-bound subset is now corrected and published in
      `nmr-diagnostics 0.1.2`, qualified source `a4969c5b`, package index
      `17ddc168`. Oversized literals reserve their explicit truncation marker
      inside the existing 8,192-character codec bound. Excess exception notes
      set the existing omission flag while retaining the first eight EXTERNAL
      values. Actual exception/observation producers, ASCII/Unicode boundaries,
      redaction, codec identity and independent public-view reductions are
      covered. Both the issued wheel and the wheel rebuilt from its source
      distribution pass all 42 installed tests; exact release logs and six
      artifact identities are in `release-artifacts/nmr-diagnostics-v0.1.2`.
      Two independent source audits are clear. Ruffer checker and formatter
      ran before and after; unrelated findings remain. This does not make
      `omitted=False` a completeness predicate or change disclosure defaults.
      SDK 0.15.10 is qualified and public, with Chef, Mol, SECS, Peak and Net
      locally accepted as recorded above. Magnet and the ProArt patch
      acceptances remain open; publication alone does not raise their runtime
      floor. Other adjacent findings in this item remain open.
- [x] Keep interpreter handoff concise by default and make the admitted model
      explanation available through the existing history tool. The SDK already
      sends catalogue metadata, not record bodies, in the successor's initial
      context; its `model_summary` is the stored claim returned on explicit
      `read_interpretation_records`. Mol's existing binding already supplies its
      explanation. Its real binding regression `744b22f` passes; the shared SDK
      regression also proves private causes and arbitrary tool arguments are
      not promoted into the history record. Update the other five bindings and
      prove catalogue/read separation, known-secret exclusion, original typed
      causes and successful following work through their maintained lanes.
      Source tests and local build/deployment adoption remain separate gates.
      Do not introduce a duplicate history store or assume a diagnostic category
      setting controls every history record.
      Net `4ab2170` is source/build/locally accepted: all 279 maintained consumer
      tests pass, explicit retrieval includes both category guidance and the
      redacted explanation, and the provider-only rollout retains the exact three
      native container records. Installed SDK 0.15.3 and interpreter source hash
      match the qualified inputs; its fresh Hello is `2026-12-04T07:28:38.542466Z`.
      The normal lane's record is
      `nmrnet-repro/tmp/20261204-072823-988467_deployment/deployment.json`.
      Post-deployment readbacks are explicitly documented as coordinator
      observations in [note 147](147_provider_history_and_moldetr_windows.md),
      separate from lane-generated records.
      All six binding source changes/tests and current local adoption are now
      recorded there. The separate generic raw-report OPERATOR/EXTERNAL
      projection correction is published in SDK 0.15.4; subsequent qualified
      0.15.6 runtime adoption is recorded above for all six fw CPU providers and
      the four applicable ProArt CPU providers. It does not add a history store or change the normal
      terminal-path ownership.
- [x] Let MolDeTr interpret a centre chemical shift in ppm and derive its model
      window automatically. Prefer this mode unless the Job explicitly requests
      an interval; retain the explicit/as-stored numerical branches. Use the
      model's existing 6144 samples at 5.12 points/Hz, with the requested centre
      as the sample-endpoint midpoint, interpolate only measured coverage and
      zero-pad outside it. Reject an outside centre or fewer than two supported
      grid points; never recenter or fabricate data. Keep source/frequency
      provenance and exact Job quotation for an explicit interval. Quotation
      proves literal provenance, while interpreting the request remains the
      model's existing responsibility. Cut over strict typed contracts, actual
      tool schema, prompt, worker, callers and evidence together, preserving
      existing explicit/as-stored results. Require numerical edge/overlap tests,
      actual schema/dispatch tests and installed input/model gates before local
      paired-role rollout. This is MolDeTr scientific input policy, not a shared
      SDK window algorithm.
      Source `a76ab540` is built and locally deployed; 11 provider, 81 unit and
      three installed worker/model tests pass. Test-only successor `7722c0e`
      additionally predicts the real SDK-prepared centre window through the
      inference runner and checks finite nonempty calibrated output, while
      retaining the unchanged exact stored-grid oracle and retirement checks.
      [Note 147](147_provider_history_and_moldetr_windows.md) records the scope.
- [ ] Implement protected provider-side processing/conversation recording through
      the existing SDK/provider owners, following [note 139](139_meaningful_error_propagation.md)
      and the [capture map](083_conversation_capture_points.txt). Prepare a flag
      and initially enable it for all Jobs, as explicitly requested. Operators
      are the intended readers. Retain admitted requests/replies, tool exchanges,
      actual correction feedback, problem explanations and processing outcomes;
      exclude credentials. Recording is background-only: failure, latency or
      capacity cannot block normal model/tool/scientific work, change an outcome,
      hold an Attempt or authorize replay. Preserve truthful gaps/incompleteness,
      bounded storage and retention. A future per-Job/API opt-in/out signal is
      undecided; no API transcript store or ingestion route is authorized by this
      item. Prove off/on, sink failure, cancellation, restart, operator access and
      credential exclusion before claiming implementation. Keep this item parked
      while the immediate failure propagation and rollout work is incomplete.
- [ ] Cut over remaining equivalent paths and consumers together; remove old
      implementations and aliases in the same coherent slice.
- [ ] Verify every applicable uploaded-input path uses SDK and nmr-input ownership
      end to end; document N/A by actual input contract, not provider name alone.
- [ ] Run focused installed-image and failure/lifetime proofs for each changed
      boundary; keep scientific results, privacy and accepted-outcome semantics.
- [ ] Record source/build/runtime adoption separately for fw and ProArt; any PA
      service cutover is a separate operational scope from this assessment.
- [ ] Perform a thorough joint unnecessary-barriers audit after the integrated workflows
      are in place, before final completion. Trace ordinary change, cold setup,
      build, deployment, cancellation and recovery end to end. Challenge repeated
      validation, approval steps, manual reconciliation, duplicated state, stale
      unfinished records, special-case commands and operator chores. Each retained
      barrier must name the concrete failure it prevents, its authoritative owner
      and the proof that a simpler automatic path cannot preserve that boundary.
      Remove redundant barriers at their owner; do not weaken real retirement,
      identity, privacy or scientific admission. Exercise ordinary success and
      interrupted recovery to prove low-maintenance operation rather than relying
      on documentation or review scores. Jointly record removed barriers and the
      evidence for necessary ones; unresolved babysitting remains open.
      A fresh ProArt observation remains open: normal Mol down/up succeeded but
      emitted `/etc/bash.bashrc: PS1: unbound variable` from noninteractive shell
      startup. Resolve ambient interactive-profile effects at the maintained
      command boundary; a system-profile workaround or another operator step is
      not the intended completion. This warning did not invalidate those commands'
      terminal zero statuses or their separately checked deployment acceptance.
- [ ] Independently audit the completed matrix for remaining duplication and
      unsupported claims. Close only when every applicable cell is evidenced.

Implementation is authorized and active. Priority is unresolved shared ownership
and lifecycle gaps, then structural convergence. Completed release and local
rollout evidence below supersedes the initial assessment; a historical open item
is not a current blocker unless the current stocktake still identifies it. Do
not spend effort on cosmetic renames before ownership is settled.

## Joint review

Prepared by the coordinator and independently reviewed with peer session
`01a23512-f212-70a3-897c-3836721a576e`. The review added all-maintained-profile
coverage, Mol/SECS GPU input-version differences, shared-module duplication,
ordinary-evolution proof and a strict distinction between justified nonapplicability
and blocked adoption. Source inspection and prior qualified receipts support this
stocktake; no new tests, provider edits, releases or service operations were run.

## Chronological implementation evidence

The entries in this section record the state at each step. Later acceptance
receipts supersede earlier source-only or pending-release statements; use the
current stocktake and remaining-work checklist for present status.

- SDK retirement recovery: source commit `c0d8c36c` allows a later explicit call
  to retry a completed, unconfirmed cleanup task. Concurrent observers still
  share one task; confirmed cleanup stays cached and the accepted result survives.
  The installed SDK test lane reproduced the old failure, then passed all 13
  interpreter-settings tests with the correction. Independent actual-diff audit
  found no remaining defect. This is source-level closure only: qualified release
  and applicable provider adoption remain open. Logs are retained under
  `nmr-provider-tools/release-artifacts/v0.12.3/focused-tests/` as
  `sdk-retirement-before.log` and `sdk-retirement-after.log`.

### Historical pre-rollout profile inventory (initial source declarations; current deployments below)

| Provider | Maintained roles/profiles | Declared runtime/input boundary |
|---|---|---|
| Chef | provider, worker-cpu, worker-cuda, weights-sanitize | CPU/API SDK0.11; CUDA0.7.10 and existing user edit; no spectral input duty; sanitizer is utility |
| Mol | provider, worker-cpu, worker-cuda, weights-sanitize | CPU/API SDK0.12/input0.2.3; CUDA SDK0.7.10/input0.1.0; GPU parity open |
| SECS | provider, native, packages-cpu, packages-gpu | CPU/API SDK0.12/input0.2.3; GPU input0.1.0; candidate qualification is not full-index qualification |
| Magnet | provider-default, provider-proart, runner-e01-cpu, runner-e02-cpu, runner-g01-cpu | SDK0.12; role-specific science; no spectral input duty identified |
| Peak | provider, nmrpeak_hf_v1-cpu-x86_64, nmrpeak_chf_v1-cpu-x86_64 | SDK0.7.4 API/native pairing; managed recovery adoption pending release |
| Net | API/checker, preparation, inference and resident provider scientific roles | SDK0.7.7; exact native/dependency declaration mapping under review |

These are declaration facts, not new installed-image proofs. This inventory does
not complete the full responsibility matrix or authorize CUDA changes.

Current SDK source already provides `JobService.pre_start_delay_seconds`, with
SDK-owned waiting, stop handling and admission rechecks. Its maintained installed
`test_job_service.py` suite passes 19 tests, including readiness timing and
failure cases. Net has since adopted that callback and proved the actual
consumer wiring with a real-429 cooldown/discovery/recovery test; no local
dispatcher was introduced.

- Shared artifact owner: source commit `6a682a47` extends the existing public
  release adapter; 47 maintained source-import/artifact tests pass. Invalid cached
  bytes, oversized transfers, HTTPS downgrade, FIFO/link refusal and retained
  cleanup failure causes are covered. Consumer deletion patches are prepared;
  authenticated release adoption remains open.
- Release `0.12.3`, source `7ffc2c38`, passed qualification through the maintained
  `publish/prepare` lane in `nmr-provider-tools/release-artifacts/v0.12.3/`.
  Qualification passed in 567.772 seconds; all nine artifact hashes and the
  source revision were rechecked. Publication is in progress, not yet a
  consumer-qualified or deployed result.

- Release 0.12.3 is public and its archive, wheel and immutable package index
  were anonymously read back byte-for-byte. Package index revision:
  `133e7768941ffe91a7405b4b6878aac378e518e6`. Host archive SHA-256:
  `732e25eec0b20dab8df2e922ccc8c485f6c45ad95d6d750f3bee3ba8ab7a6533`.
- Five peer host consumers adopted that archive. Chef `4fa0057` and Mol `9d46ab6`
  remove their downloader copies; their 63/54 operator tests and real cached
  artifact CLI checks pass. SECS `6368c04`, Magnet `3bfa1e89`, Peak `926f9d8`
  adopt the same verified host archive. Source was pushed/synced; peer recorded
  exact before/after equality for 24 ProArt containers. This is host adoption,
  not a runtime SDK upgrade.
- **Historical blocker, resolved for the selected CPU deployments below:**
  Net originally ran Python 3.12.12 and Peak 3.12.16, while SDK 0.12.3 requires
  Python >=3.14. Both candidates required matching environment and scientific
  qualification; neither used a Requires-Python bypass. Net retained its
  scientific family pins except the necessary LMDB cp314 update and qualified
  advisory fixes. Peak's scientific ABI changes required the exact six-case gate.

### Current source, build and deployment evidence

- Chef `07ad392`, Mol `26f72c1`, SECS `6628b2f`, Magnet `f0b1f7cc`:
  source pushed and synchronized to ProArt; paired CPU images built and checked;
  four fw providers activated with SDK 0.12.3, fresh accepted Hellos and zero
  early restarts. Receipt: `chefnmr2-repro/tmp/20261202-171502-162402_deployment`.
  SECS remains mock-index. ProArt services and CUDA were unchanged. Four old
  Chef/Mol image IDs were no longer inspectable: rollback image retention was
  not proved and is not claimed.
- Net `a88460c` is pushed and deployed on fw: all five running roles report
  Python 3.14.10 and SDK 0.12.3, zero early restarts and healthy configured checks.
  Final images were built from `eff342f`; `a88460c` only adds test fixture
  corrections to that production source. API accepted Hello at
  2026-12-02 18:24:33.565253 UTC. Receipt:
  `nmrnet-repro/tmp/20261202-182357-166194_deployment`.
  Qualification includes 256 SDK integration tests, 55 interpreter tests,
  18 interpreter-probe tests, 50 result tests, five actual model parity tests,
  exact checkpoint-state proof and real native geometry/SMILES checks.
  Model assets, oracle and tolerances are unchanged. The five old running-image
  IDs were no longer inspectable before activation; rollback retention is not
  claimed. Full diagnostic-history publication remains an explicit SDK-bound
  limitation in note 028, not a completed maximal-integration cell.
  **User priority is local deployment; all further ProArt work is deferred.**
- Peak runtime `17c0623` (documentation successor `e2b527e`) is pushed and
  deployed locally. All three roles run SDK 0.12.3/Python 3.14.10 with zero early
  restarts; API accepted Hello at 18:24:59.446390 UTC. Exact final image IDs
  passed the six unchanged scientific cases, including two prose requests.
  Tests: 271 unit, 121 repository, six contract, four integration; original held
  outcome/retirement recovery preserved. Receipt:
  `nmrpeak-repro/tmp/20261202-173036-274233_qualification/qualification.json`.
  Transformers 4.55.4 has an explicit workload-specific advisory assessment;
  this is not a claim that the dependency has no advisories. CUDA is unchanged.

### Local-first acceptance

- [x] All six selected CPU providers running on fw with SDK 0.12.3.
- [x] All 21 provider/worker/proxy containers running, zero restarts, configured
      health checks healthy at the final readback; all six API directory Hellos
      accepted. SECS remains the selected mock-index deployment.
- [x] Final public-state inventory and Hello readback retained in
      `nmrnet-repro/tmp/20261202-182357-166194_deployment/` as
      `local-six-providers.json` and `local-six-hellos.txt`.
- [ ] Broader common-floor checklist above remains open. Local startup is not
      proof of every maintained profile, all common structure or lossless
      diagnostic-history publication. ProArt work remains deferred.

### Newly verified input-owner question

Net's molecular coordinate decoding is outside nmr-input's spectral transforms,
but its bounded ZIP access is not automatically N/A. Current released
`nmr_input.access.SourceAccess` accepts immutable in-memory snapshots; file
staging is not required for `scope`/`read`. Net's `upload_archive.py` duplicates
archive preflight, selection and decompression limits. Exact NUL-name, duplicate,
CRC, declared/actual length, listing-budget and operational-error semantics are
being compared before replacing it. Keep this responsibility open until the
shared owner can preserve the actual consumer contract; do not add a cache
filesystem simply to make it fit.

First shared correction: nmr-input commit `84cc23d` rejects NUL-containing ZIP
member names at the common index, before inventory or selection can expose a
truncated alias. Independent audit corrected an overly broad normalization
comparison to an exact NUL check. Both installed-wheel and source-rebuild lanes
passed 126 tests. This is source qualification, not yet a released dependency
or Net adoption. Commit `5a7327a` adds full-read length equality, with decoded
bytes charged before rejection so retries cannot evade the scope budget;
partial streaming reads remain allowed. Independent audit and both 128-test
package lanes passed. Remaining reuse work includes metadata listing without
conflating compressed Upload size with expanded-byte discovery budgets, and
separating pure byte access from required parser scratch ownership. Existing
scientific discovery limits and explicit scratch locations must remain intact.

nmr-input **0.2.4 is now published** from `e4df30a`, with immutable listing
`2ed494e` and wheel SHA-256
`d2587d72de66126eeb256c8057d3e94d3add7b51f23a1a8f5033e5e154a0e3bb`.
Commit `894454b` supplies scratch-free `SnapshotAccess.members` while retaining
the existing `SourceAccess` scratch and scientific-scope contract. Release
qualification repeated 129 tests against both installed wheel and source
rebuild; the publisher downloaded and compared every uploaded asset before
publication. Receipt: `nmr-input/tmp/20261202-185602-731875_release`.
Provider adoption remains open. Net's unsupported ZIP-version and actual
post-index count refusals still need exact comparison before its local reader
can be deleted; shared API availability alone is not consumer completion.

Follow-up `10c3dbb` closes those two shared refusals and bounds overflow reads
to one byte beyond the member/scope budget. Both package lanes passed 132 tests;
the independent audit is clear. Release 0.2.5 now includes these corrections
and the public/private diagnostic boundary fix in `cb4af45`; generated index
`bc2c0e1` is pushed. Its wheel SHA-256 is
`2bec4f4b5413298f444849ad2714e19200ac6bd6ddcd1cab37d858f55f82a2c7`.
Both installed-wheel and source-rebuild qualification passed 132 tests. The
actual Net adapter passed 24 archive tests against that exact wheel before
publication, then 169 provider tests and 257 installed-provider integration
tests. Receipt: `nmr-input/tmp/20261202-192009-458871_release`; Net evidence:
`nmrnet-repro/tmp/20261202-191609-545059_test/logs/`.
Net source qualification is complete at `47bd000`: the corrected serial
native-image lane passed 109 tests and the image-workflow lane passed 150,
including the earlier timing-sensitive checker cases. The final record is
`nmrnet-repro/tmp/20261202-191609-545059_test/result.json`; prior failed
attempts remain identifiable in its logs. Regular offline image builds from
the publicly acquired release passed. All five local Net roles now run SDK
0.12.3 and nmr-input 0.2.5, with zero early restarts and accepted Hello at
20:17:02.042839 UTC. Installed provider checks passed all four cases and
prediction imports passed. Runtime source is `47bd000`, with the test-only
`652a957` successor; both are pushed. Deployment proof:
`nmrnet-repro/tmp/20261202-201522-392846_deployment/deployment.json`.
All 21 local provider containers are running and configured health checks are
healthy. The other 16 starts predate this rollout; no exact before/after
comparison is claimed for them. Old Net image IDs became unavailable after
builds, so rollback-image retention is not claimed. No ProArt changes occurred.

Mol/SECS applicable local CPU adoption is complete: Mol `e3aacb3`, SECS
`b997e98` (docs successors `de85584` and `1c0a6f7`). The peer recorded
227 passing installed tests, nmr-input 0.2.5 / SDK 0.12.3 in six running roles,
zero restarts and accepted Hellos at 19:36:27 and 19:40:07 UTC. SECS is explicitly
`localhost-mock-index`; an initial wrong full-index selection was stopped and
recovered through confirmed worker retirement, without deleting volumes or
weakening guards. Evidence: `secs-repro/tmp/20261202-194128-764138_deployment/deployment.json`.
Mol's resolver also advanced filelock and MarkupSafe; scientific pins and
protected CUDA profiles remain unchanged. ProArt was not changed.

### Remaining owner boundaries verified in current callers

- Capacity probes in Chef/Mol/SECS currently use ordinary Python subprocesses.
  Replacing Docker argv with a nested shell owner alone does not establish
  cancellation safety: the Python caller can exit before the child finishes
  retiring its worker. Shared extraction remains open until the caller joins
  that cleanup on cancellation, with a held-worker test before any deployment
  stop. The first adapter sketch was rejected, not integrated.
- Magnet captures interpreter settings separately for each offering. The SDK's
  single service-wide readiness callback cannot express independent offering
  cooldowns: minimum admits an unready offering; maximum blocks ready offerings.
  Chef and Peak also mix typed and prose inputs, so a global prose gate would
  delay jobs that do not use an interpreter. Peak's `prose_retry_seconds` method
  has no production caller. These are open admission-granularity questions,
  not evidence that existing method names prove integration.

### Unnecessary-barriers audit candidates (not yet adjudicated)

- NMRNet's maintained image test lanes select fixed module lists, while the SDK
  already supports an explicit `TEST_PATTERN` for bounded runs. The last two
  small image-input corrections required a 109-test, 585-second serial lane;
  unrelated full-pipe tests had previously suffered contention during parallel
  runs. Compare the existing selector contracts before adding anything: a
  common explicit subset must retain the same container grants, owner and
  retirement proofs, and must never make a subset appear to be whole-suite
  acceptance. Decide whether the current selection barrier earns its cost.

- Net image cleanup currently refuses 21 older unfinished records, including
  failed build/test/probe/lock operations. The current qualification and rollout
  records were correctly closed through the shared owner. Audit whether known
  pre-dispatch/confirmed-terminal failures are left unfinished and whether each
  operation actually has the image effects that justify blocking pruning.
  Preserve real unresolved effects; do not synthesize settlement from age or
  absent receipt alone. Fix future lifecycle ownership before performing a
  bounded, evidence-backed reconciliation of the old records.
- Image IDs recorded before local builds were no longer inspectable immediately
  before Net rollout despite no successful image-pruning pass. Determine the
  actual image-store/export behavior and the intended release/rollback contract.
  Do not claim rollback retention from a recorded ID or a running container.

### Known pre-effect capture failure correction

Net host source `746780d` closes a failed Git/filesystem image capture only after
its local process owner confirms retirement. Directory creation is inside that
same owned phase. Partial inputs, diagnostic log and original exit status remain
available; uncertain capture stays unfinished. The real shared cleanup guard
accepts the failed record and continues to reject uncertainty. All 11 maintained
image tests passed, with independent diff/AST audit; Ruffer checker and formatter
ran before the regression change. Evidence:
`nmrnet-repro/tmp/20261202-202527-802876_test/result.json`.
This does not assert that a retired Docker client proves engine-side settlement,
and it does not reconcile older unfinished runs or change live services.

### Offering readiness implementation (not released or deployed)

SDK source `690fbb4c` adds a per-offering cooldown to `JobOffering`. Ready offerings continue;
cooled Jobs remain unattempted and are revisited by normal cursor traversal. The
service-wide gate and original capacity-held page behavior remain unchanged.
All 23 focused installed service tests passed, including real START ordering,
two-page cursor recovery, all-cooled pacing and causal shutdown; two independent
actual-diff audits found no blocker. Mixed-input readiness remains open.

The native-host integration command did not reach tests: maintained examples
still require SDK 0.11.0 while the candidate is 0.12.4. This is a real regular-flow
validation barrier, not a passed check. Ruffer formatted/checked the service file;
both test-file operations were attempted but cannot parse existing Python 3.14
template strings. Evidence: `nmr-provider-tools/tmp/20261202-203507-975206_test.failed/result.json`.

### Shared build preflight barrier corrected

Chef `3e6c04c` and Mol `36090af` now settle failures in their pure captured-input
phase before engine dispatch: missing/stale locks, unavailable or corrupt local
tools, and interrupted local capture. Partial evidence remains; publication
failure retains both causes. Post-capture engine uncertainty remains unfinished.
The original source failed the regression; final maintained operator suites
passed 71/62 tests with independent actual-diff audit. Both Ruffer tools ran;
unrelated checker findings remain. Evidence:
`chefnmr2-repro/tmp/20261202-202631-701078_qualification`. No runtime changes.

### Maintained profile inventory refinement

Five-provider source/consumer evidence is recorded in
`chefnmr2-repro/tmp/20261202-205127-514806_assessment/assessment.json`.
Protected CUDA compatibility remains genuinely open: Chef's current provider
expects the newer worker readiness packet while its CUDA SDK emits the older
packet; Mol's CUDA pins lack current Upload/inspection imports; SECS GPU package
locks target Python 3.12 while the current package build uses 3.14 and current
worker code requires newer inspection APIs. These are source compatibility
findings, not live GPU tests or permission to modify protected profiles.
Peak's separate benchmark-cu128 and Magnet's CUDA lock targets must remain
distinct from API offerings and qualified CPU build profiles.

Peak source `ce11587` also corrects the benchmark image entrypoint expectation
to the actual selected-image Python path. The regression failed before the fix;
all 23 maintained benchmark tests passed afterward, with independent audit.
No CUDA environment, model, image build or runtime changed. Evidence:
`nmrpeak-repro/tmp/20261202-204603-117625_qualification`.

### Exact input-read refusal classification

SDK source `9dddc281` recognizes only the latest retired API failure for the
exact Job-input GET and analysis-kind query, with the admitted public 404
`resource_not_found` problem. The API deliberately hides whether the Job is
missing or inaccessible; the internal `provider_job_not_found` name is not a
public protocol code. Other responses, stale failures and uncertain transport
still propagate. All 25 installed API boundary tests passed with independent
review; existing API AST is unchanged apart from the new predicate. This is
the API prerequisite, not yet the completed mixed-input discovery integration.
Evidence: `nmr-provider-tools/tmp/20261202-205407-696791_test/result.json`.

### Regular integration barrier resolved

SDK `39604064` qualifies scratch copies of all four standalone examples against
the current candidate SDK. Only the exact SDK dependency changes; API extras,
other metadata, scientific locks and files remain intact. The original strict
installed dependency checks still run. This removes manual example pin updates
as a prerequisite for every candidate qualification. A repeated pin in a
description no longer causes a false refusal.

The regular integration lane passed all 461 tests, including the installed
examples and native-host tests. The final precise-literal correction then passed
all 11 focused dependency tests and independent review; the four real example
projections remain identical. This resolves the previously recorded native-host
validation barrier for offering readiness. Public release and consumer adoption
of readiness remain pending, and mixed-input admission is still open. Evidence:
`nmr-provider-tools/tmp/20261202-204557-903495_test/result.json`.

### Mixed-input readiness released; consumer adoption pending

SDK `293795b1` adds input-specific offering readiness using one bounded serial
read after capacity admission, with all mutable facts rechecked before START.
The original verified object transfers to the Attempt; no second input GET or
payload cache is introduced. Deferred prose does not block typed work on later
pages. Only the exact settled public not-found input refusal is skipped.
Other failures preserve the old one-shot input-read contract.

All 28 installed service tests passed, including 51 Jobs over two pages, exact
input transfer, mutable admission races and held transport cancellation. Two
independent audits cleared the actual diff. Sessions for eligible Jobs are
assembled at the original provisional-controller boundary; scientific work
still requires START. Deferred Jobs do not construct sessions. Evidence:
`nmr-provider-tools/tmp/20261202-210027-615171_test/result.json`.
Release 0.12.5 is public from source `ff6d4f90`, with package index
`8b797a55122482f46b091495ed33aa52517df787`. Exact artifact qualification passed
1,328 unit, 18 contract, 339 integration, 18 rebuilt-package contract and 303
native tests. The release owner downloaded and compared uploaded artifacts before
publication. Evidence: `nmr-provider-tools/release-artifacts/v0.12.5/`.
Host archive SHA-256 is
`a4d923dabcbad1fa12520e0512019ac8d9855b2cdb63797640a082dffa82ceab`.
All six CPU consumers subsequently acquired and deployed this release through
their maintained workflows. This closes the readiness release adoption slice,
not the residual generic infrastructure and profile gaps in the matrix.

Net host adoption `6869896` used the normal public updater; the maintained
verifier and independent comparison of all 133 archived payload entries passed.
Only release pin and manifest provenance changed in that host slice.

Net runtime adoption `64a3b41` is committed, pushed and deployed locally through
normal public acquisition, three maintained offline image builds and maintained
`up DEPLOYMENT=nmr-localhost`. All five running roles report SDK 0.12.5 and
nmr-input 0.2.5, with zero early restarts; all configured healthchecks are healthy.
The API accepted Hello at `2026-12-02T21:38:09.541664Z`. The 16 other provider
containers match their exact pre-rollout public state. Validation: 1 service,
39 process, 2 runtime-composition, 170 provider-unit and 4 final-image tests pass.
Net keeps its appropriate existing service-wide callback; no new offering hook
was needed. Evidence: `nmrnet-repro/tmp/20261202-213032-819735_acquire/`.
Old image IDs were unavailable after tag rebuilds; rollback availability is not
claimed. Optional image cleanup still refuses the original unfinished run, which
remains open in the unnecessary-barriers audit. No ProArt operation occurred.

Later stability observation: Net's provider restarted once at
`2026-12-02T21:53:22.515922787Z`; the other four Net roles did not restart.
Its configured fail-fast Hello policy propagated a retired refresh HTTP timeout.
The released SDK already authorizes fresh current announcements through
`can_refresh_hello`; Net still rejects that recovery. This is an open consumer
integration/barrier defect, not a sustained-zero-restart claim. The original
startup acceptance above remains scoped to its observation time.

Net host-only repository input capture now settles confirmed failures before
owner mapping or worker dispatch (`34b2870`, pushed). Partial inputs and original
status remain in `.failed`; unconfirmed local retirement remains unfinished.
The new regression failed on the prior source, and the final maintained launcher
suite passed all 151 tests, including actual cancellation and private-cause
checks. Mandatory Ruffer checks/formatting ran on both affected test files;
unrelated findings remain, and formatting-only AST equivalence was verified.
Independent final review cleared the three-file diff. Evidence:
`nmrnet-repro/tmp/20261202-214158-788212_test/result.json`.
This does not settle past uncertain workers or replace raw offline worker
execution; those remain separate lifecycle gaps.

Five-provider readiness adoption was independently handed off with source,
installed tests and local Hello evidence: Chef `62582b7` (26 tests), Mol
`e36fca0` (4), SECS `22ea4f8` (70, mock-index), Magnet `dc5c0313`
(1 contract and 2 integration), and Peak `fcc6c1b` (4 composition, 10 input,
10 retirement). Their 16 roles reported SDK 0.12.5 and zero early restarts.
The combined 21-role snapshot correctly records Net's later provider restart;
it is not an all-zero stability claim. Evidence is retained in each provider's
`tmp/20261202-213341-*_qualification`, with Peak in
`tmp/20261202-213637-525733_qualification`. No ProArt operation occurred.

Net Hello recovery correction `d38465a` is pushed. Its actual foreground TLS
timeout test recovers in the same process before Jobs discovery; heartbeat is
60 seconds and recovery 2 seconds in the test, distinguishing the two owners.
A correlated 400 refuses recovery, sends the SDK's empty withdrawal, and exits
without discovery. All 41 process tests pass; independent diff audit is clear.
The production binding uses existing recovery maximum 30 seconds and SDK
`can_refresh_hello`, preserving fresh-snapshot, retirement and Retry-After
authority. Local image build passed; activation evidence follows separately.

Net correction `d38465a` is now deployed locally. The API accepted Hello at
`2026-12-02T22:13:25.911897Z`; all five roles are running with zero early restarts
and configured health checks healthy. Provider and interpreter use image
`sha256:2e3e0b3427de8b754e27bb825002055ae707bb8d77c86d7f51b2f9013880bfcb`.
Prediction, reader and smiles preserve their previous IDs and start times.
This is fresh startup acceptance plus the actual timeout-recovery test, not a
new long-duration soak. Receipt:
`nmrnet-repro/tmp/20261202-220440-328753_test/result.json`.

The old Net provider build `20261202-115214-908370_build` is now truthfully
`.failed`. BuildKit reference `tzvi1zvu9lcksklsbq5qnjnoy` independently proves
completion and failure against the exact captured input and wheel identities.
Under the historical owner's same exclusive checkout lease, the reconciliation
checked current same-UID client command lines and all engine container mounts;
no owning reference remained. An unnecessary all-process cwd/FD census was
removed after confirming it inspected unrelated systemd state rather than the
build owner. Original CLI status remains unknown, original inputs/logs remain,
and no images were removed. Evidence lives in that run's
`inputs/engine-settlement.json` and `images.json`. This settles one evidenced
past operation, not all unfinished operations or the raw offline worker gap.


Net's contained-test, probe and archive-worker port is qualified and pushed
as `3d60d7e`. It routes
workers through the released acquisition owner and gives test workers their
explicit numeric execution identity while preserving mapped ownership for
host-written outputs. The real kernel probe passed with network/root/source
writes denied and output owner 1000:1000. The acquisition lane passed 77 tests.
The diagnostic caller run was canceled through its exact owner; it retired its
worker and published `.failed` with exit 143 at
`nmrnet-repro/tmp/20261202-230449-351130_test.failed`.

Before deleting Net's displaced raw-worker private-client tests, their missing
configuration/environment proof was added to the SDK's actual scope tests
(`ddab442a`, test-only, pushed). All 48 scope tests passed. Net retains its own
preflight, immutable capture, image inspection, result-publication and probe
proofs. All 142 final maintained caller tests passed, including exact post-join
cancellation, retained unknown outcomes and unchanged native signal assertions.
The durable receipt is `nmrnet-repro/tmp/20261202-222601-873504_test/result.json`.
Original owner-mapping uncertainty without a run-level retirement receipt stays
open; this is not a claim that every remaining host workflow is consolidated.
No runtime or ProArt change is implied by this host-only work.

## Published endpoint reader adoption — 2026-12-02 23:39 UTC

Chef `899d08f`, Mol `c255bab`, and Magnet `bb8f87e4` use the released
SDK 0.12.6 endpoint reader directly and have deleted their three local scanner
modules. Ordinary acquisition, installed tests, image builds and local maintained
activation are complete. Their terminal qualification receipts record:

- Chef: 28 provider tests, native unit tests, actual cold/warm inference,
  two ordered batches with three entries, and retirement. Fresh Hello
  23:36:45.317222Z follows the new provider start; the earlier incumbent refresh
  remains distinguished in the receipt.
- Mol: 7 provider, 30 normative and 43 adversarial native tests, plus 3 actual
  model tests. Its existing combined scientific/test image retains the SDK API
  extra required by real provider/native integration tests. Only the SDK package
  changed in the final lock; no extra test-image framework was added.
- Magnet: 4 scientific declaration, 1 contract and 2 integration tests; fresh
  Hello 23:36:13.477845Z. Provider and both selected CPU runners report 0.12.6.

Evidence: each repository's `tmp/20261202-230903-*_qualification/qualification.json`
(Chef `293654`, Mol `301257`, Magnet `309852`), including actual runtime versions,
activation outcome, test scope and limitations. No ProArt or protected CUDA work.
Net's scanner adoption is also qualified below; Peak/SECS remain open.

## Net shared endpoint reader — source and local runtime closed

Commit `24a95a61b633af5f44b34b5a49c068b19a764b21` is pushed. The published
SDK 0.12.6 reader now owns directory enumeration, TOML parsing, ordering and
sibling-reference resolution. Net retains its existing material capture, strict
key admission, private causes, digest framing and proxy routing. The documented
SDK directory limits replace Net's former hidden-file exclusion and aggregate
size cap; no second scanner or fallback remains.

Ordinary public acquisition and offline provider/geometry/prediction builds
passed. Installed configuration 27, runtime 2 and interpreter-ambiguity 18 tests
pass; independent source and fixture audits are clear. Maintained local `up`
returned zero. All five roles report SDK 0.12.6 and zero early restarts; the four
configured health checks are healthy. The provider has no Docker health check;
its fresh accepted Hello is `2026-12-02T23:44:37.815387Z`, after startup.

Receipt: `nmrnet-repro/tmp/20261202-233440-175167_qualification/result.json`.
Scientific pins/assets, credentials, CUDA and ProArt were unchanged. Optional
image retirement still refuses an older genuinely unresolved test run; no bypass
or removal was used. Full SDK settings construction and the remaining generic
host owners are still open, so this does not establish maximal integration.

## Direct SDK factory ownership — Net and SECS follow-up

Net `738db89` deletes the local endpoint carrier and the repeated factory/service
construction. Config captures SDK `ChatEndpointFactory` objects directly;
`InterpreterSettings` owns their shared services and managed conversations.
The existing explicit route admission remains, and routed factory validation
starts no I/O. The supported SDK constructor handles this captured-factory duty
without a second material read or a new metadata cache. Net's stricter key
newline policy remains an explicit policy-parity question, not proof of complete
uniformity.

All 88 existing configuration/runtime/ambiguity/process tests pass unchanged;
independent design and actual-diff audits are clear. The committed source is
pushed, the provider image built, and maintained local activation passed. Fresh
Hello: `2026-12-02T23:53:01.947328Z`; five roles running with zero early restarts.
The exact three scientific container IDs, image IDs and start times are unchanged.
Receipt: `nmrnet-repro/tmp/20261202-234713-551982_qualification/result.json`.

SECS `d6dea49` also uses the canonical SDK reader and `from_config`, deleting its
local parser, descriptor dataclass and remapping. Its terminal receipt records
70 provider tests and one isolated end-to-end test, paired CPU builds and
successful local mock-index activation on SDK 0.12.6. Fresh Hello:
`2026-12-02T23:48:22.743747Z`. Evidence:
`secs-repro/tmp/20261202-234042-713436_qualification/qualification.json`.
Peak composition is still under peer qualification. ProArt and protected CUDA
remain untouched; the wider host ownership and profile gaps remain open.

## Unfinished-test barrier review — historical ownership not inferred

Net `tmp/20261202-125845-014167_test.in-progress` still blocks optional image
retirement. A proposed settlement based on the absence of `mapped-owner` was
rejected: the declared revision `62a1875` explicitly removes that file after
mapping, so its absence cannot prove that dispatch never happened. That revision
also predates the dated-run port, leaving the exact worktree owner unrecorded.
Current code order cannot substitute for historical ownership evidence.

No run status, receipt, image or process was changed. The missing original
retirement evidence remains open; the current SDK-owned worker path now retains
an explicit retired receipt and joins its controller before terminal publication.
This is an identified old-state reconciliation gap, not permission to bypass the
shared retirement guard or mark the common-floor goal complete.

### Current maintained-profile inventory — 2026-12-03

Independent source review confirms the following profile boundaries. These are source
inventory results, not additional image or deployment qualification. Every duty still
requires its behavior/retirement/maintenance evidence before its checklist cell closes.

| Provider | API/native CPU roles | Separate maintained profiles | Remaining generic-owner gap |
|---|---|---|---|
| Chef | provider, worker-cpu; SDK 0.12.6 | protected worker-cuda; weights-sanitize; Python 3.13 ANTLR utility | local runtime/build orchestration |
| Mol | provider, worker-cpu; SDK 0.12.6, nmr-input 0.2.5 | protected worker-cuda, weights-sanitize; both deployment declarations select CPU | overlapping runtime/build and real capacity duties |
| SECS | provider/native SDK 0.12.6; provider/packages-cpu nmr-input 0.2.5 | packages-gpu is selected by dapp32 declaration; no SDK pin in package images | capacity projection/probe orchestration; GPU ABI/import parity unqualified |
| Magnet | provider-default/provider-proart; runner-e01/e02/g01-cpu | test image and distinct CUDA lock targets | compare local deployment preflights against shared owner |
| Peak | provider, HF/CHF CPU; SDK 0.12.6 | test base; independent benchmark-cu128 scientific comparison | local deployment orchestration; benchmark is not an API offering |
| Net | provider/interpreter, geometry reader/smiles, CPU prediction; SDK 0.12.7 | checker, baseline, weights and acquisition utilities | deployment effects and material policy use shared owners; remaining build/profile duties under comparison |

Chef/Mol build.py remains duplicated; their runtime orchestration still shares generic duties. Chef's no-source capacity probe was subsequently deleted as recorded below.
SECS shares the capacity responsibility but has different application/staging projections.
Their ordinary Python subprocess boundary does not yet prove cancellation joins nested
acquisition cleanup. Centralizing it unchanged would not close that defect.

Upload/spectral decoding is genuinely inapplicable to Chef, Magnet and Peak's current
typed/prose contracts. Mol and SECS use SDK Upload ownership plus nmr-input spectral
readers. Net uses nmr-input SnapshotAccess for archives, with local scientific geometry
parsing; it does not have a spectral-decoder duty. Protected GPU mismatches remain open,
not scientific N/A or qualified CPU equivalence.

Peak's full endpoint composition cutover is verified from
`nmrpeak-repro/tmp/20261202-234042-854391_qualification/qualification.json`:
source `891c559`, dependency commit `b31881b`, 26 interpreter + 4 composition +
4 actual TLS fallback + 5 event + 7 offline fixture tests, all three CPU roles
SDK 0.12.6, maintained deployment exit 0 and accepted Hello at
2026-12-02T23:58:15.710935Z. No new numerical, CUDA or ProArt qualification is claimed.

### Net shared route chooser closure

Commit `87f7e28` removes the duplicated terminal menu/parser and uses the released
operator chooser. Local explicit-input provenance and interface validation remain
in a thin adapter. Final maintained lanes passed: 174 wheelhouse, 142 image/launcher,
and 79 acquisition tests. Independent diff/fixture audit is clear. No live services
changed. Receipt: `nmrnet-repro/tmp/20261202-235949-815235_qualification/result.json`.

The broader operator-inputs diagnostic run also exposed offline archive retirement
and package apply/cancellation fixture failures. These paths do not call the chooser;
their strict assertions remain unchanged and the cause is still open. This is not
a claim of whole-repository test completion.

### Common deployment checkout lease — all six source callers

Net `d3e6280` joins Chef/Mol and the peer's Magnet `49be872d`, SECS `927cf50`,
and Peak `d4aa428` on the released `checkout_image_lease`. Local duplicate flock
implementations are removed. Net's four focused host tests prove actual lock
contention before effects, exclusive coverage during up/down, original failure
propagation, release after failure, and retained image-selection admission. Module
CLI import/help passed. No live deployment or image change was needed.

The peer additionally replaced the three image-retirer lease copies in Magnet
`8690f619`, Peak `c5f5fd4`, SECS `83bbc5d`, with actual lock/busy/exception proofs;
SECS's automatic busy disposition remains confined to lease acquisition. Evidence:
`magnet-deploy/tmp/20261203-001927-596621_assessment/assessment.json` and
`magnet-deploy/tmp/20261203-002431-747041_qualification/qualification.json`.
The detailed five-provider duty supplement is the former run's
`outputs/profile-duties.md`; it supplies applicability evidence without claiming
new installed-image, GPU or ProArt qualification.

### Offline operator fixture closure

Net `74d5ef1` closes the diagnostic failures recorded above. The complete maintained
operator-inputs lane passed 80 tests. Archive fixtures now select the actual SDK
acquisition protocol and prove offline worker grants, exact retirement and empty
worker state while retaining byte/inode/mode/mtime checks. Two package tests allow
the existing 20-second preparation budget before injecting cancellation; their
5-second post-signal joins, statuses, process disappearance and private-config
removal assertions are unchanged. No production timing or cleanup rule changed.
Evidence, including the serial red run and final green run:
`nmrnet-repro/tmp/20261203-002223-626967_qualification/result.json`.

Chef `0321613` removes its source-capacity probe and unconditional-None hook: the
product has no Upload/source-staging duty. Actual selected-image check-config before
stop remains. 45 normative + 16 adversarial operator and 28 installed provider tests
passed; local provider-only activation received Hello at 2026-12-03T00:31:43.479885Z,
with the scientific worker unchanged. Receipt:
`chefnmr2-repro/tmp/20261203-002746-172007_qualification/qualification.json`.
Mol and SECS still have real source-capacity duties; those remain open for common
ownership and joined cancellation. The rejected generic Python controller was not
integrated.

### Current shared-owner work — 2026-12-03

SDK source `e21055bd` contains captured endpoint factories (`dad386ae`) and
preservation of ignored cancellation during native cleanup (`3a561e8a`).
Focused maintained checks passed: 15 installed SDK unit tests, 49 acquisition
scope tests and 63 native supervisor tests. Independent actual-diff audits cleared
both slices. Full v0.12.7 publication qualification is running; this is not yet
public-release or consumer-adoption evidence. Logs and scoped results are under
`nmr-provider-tools/tmp/20261203-003854-493069_qualification.in-progress/`.

SECS `8fad850` moves wheelhouse retained-run allocation after local acquisition
preflight. The original source failed four no-dispatch cases; 8 artifact, 9 retention
and 8 wheelhouse tests pass after the correction. Dispatched failure still depends
on the exact retirement receipt, and the narrow mark-active/before-scope cancellation
window remains conservatively unfinished. No runtime changed. Evidence:
`secs-repro/tmp/20261203-005137-434319_qualification/qualification.json`.

### Published shared owner 0.12.7 — 2026-12-03

Release source `e21055bd` and generated index `03d69964` are pushed. Exact artifacts
passed 1,339 unit, 18 contract, 339 integration, 18 rebuilt-contract and 303 native
tests. Anonymous HTTPS readback of all nine artifacts matched the qualified bytes.
The archive hash is `fb7651bb4adbcd15646f092bd92048bb80db85e5d486d6740bf8fa0dd96e2b1d`.
The runtime wheel changes only `interpreter_settings.py`; the other 155 package
files are byte-identical to 0.12.6. The native cleanup helper in the archive is
byte-identical to the independently reviewed and tested source.

Evidence: `nmr-provider-tools/tmp/20261203-003854-493069_qualification/result.json`
and `nmr-provider-tools/release-artifacts/v0.12.7/public-readback/verified.json`.
This supersedes the preceding publication-pending status. Consumer adoption is
still separate: Net's regular acquisition and five peer-owned host updates are
underway; no deployed-adoption claim is made here.

### Six host adoptions and Net material-owner cutover — 2026-12-03

All six source checkouts now pin the same public 0.12.7 host archive. Five peer
commits are Chef `0cc06f7`, Mol `e27db4f`, SECS `9007e6f`, Magnet `ce4f0ef3`, and
Peak `fb6dc81`; their HEAD/origin and exact release pin were independently read
back. These are host source adoptions, not new runtime version claims.

Net `a8af48f` is pushed and locally deployed. It deletes its local endpoint
material/factory builder in favor of SDK capture, preserving descriptor digest,
ordering and later route binding. Canonical key endings are explicit in tests
and documentation. Normal acquisition, 88 installed consumer tests, three offline
CPU builds and maintained up passed. All five running roles report SDK0.12.7 and
zero restarts; four configured healthchecks are healthy, while the provider has no
Docker healthcheck. Accepted Hello at 2026-12-03T01:11:56.852170Z follows provider
startup at01:11:51.113018Z. No scientific dependency or model asset changed.

Receipt: `nmrnet-repro/tmp/20261203-005507-611701_qualification/result.json`.
The three predecessor image IDs could not be inspected before up; rollback-image
retention is not proved. The earlier unfinished test record continues to defer
optional image pruning, without a guard bypass or any removal. Source/image/live
adoption is closed for this slice; broader deployment/capacity ownership remains open.

### Bounded Net native-image test selection

Net `d5c6fed` adds explicit `TEST_PATTERN=test_<name>.py` to only
`make test/repository/native-images`. It selects existing curated cases, including
class-only restrictions, without widening container grants. Omission retains the
full lane; invalid, empty, unknown or wrong-lane selections refuse before engine
work. The retained request records the subset filename. This removes the need to
rerun unrelated native tests for a small image-port correction.

Independent actual-diff audit is clear. Maintained launcher 145, operator-input
81, and selected native four cases passed. Ruffer checker and formatter ran before
Python edits; formatting AST equivalence was verified and unrelated findings were
left scoped out. Receipt: `nmrnet-repro/tmp/20261203-011728-481630_qualification/result.json`.
This is a source-only workflow change; no service or scientific image changed.

### Net installer command ownership

Net `d90141e` removes local reconstruction of the released installer's offline
pip install and consistency-check commands. Net retains its scientific-version
conflict admission and exact installation-report evidence. The prediction image
now keeps the canonical installer package through its installation step, matching
the other images, and removes it with the existing build directory afterward.
The initial prediction build exposed the previously deleted installer package;
that failure is retained rather than reported as a successful attempt.

Independent actual-diff and input-closure reviews passed. Eleven provider-image
and 17 selected inference-input tests passed; all three images built offline
from the final committed source. This qualifies build-time ownership, not a new
scientific model result or runtime rollout. Running services remain on their
previously qualified image IDs. Receipt:
`nmrnet-repro/tmp/20261203-013428-999873_qualification/result.json`.

The Net profile matrix was independently checked against actual build choices
and callers. It explicitly places nmr-input archive access in the geometry
reader, while SDK JobUploads remains owned by the API provider. Dependency
removal from the other images was subsequently qualified as recorded below.

### Net input dependency placement accepted locally

Net `79ff073` is pushed and locally deployed. The provider and prediction build
contexts no longer contain the nmr-input lock or wheel. Geometry and the existing
mixed test environment request that lock explicitly. Eager decoder imports moved
to the two leaf archive operations; protocol constants, archive admission and
scientific transformations remain unchanged. No new module, fallback or test-only
image was introduced.

Independent role/import/capture review passed. Maintained tests: 11 provider-image,
16 upload, 24 geometry/archive unit, 17 inference-input, four installed-provider
and eight native-geometry tests (80 total). An additional exact-image offline
prediction probe proved package absence and real configuration admission, with
its SDK retirement receipt. All three final images built through ordinary offline
profiles. Actual five local roles report SDK 0.12.7; only reader/SMILES, sharing
the geometry image, report nmr-input 0.2.5. All five run with zero restarts; the
four configured healthchecks are healthy (provider has no healthcheck). Accepted
Hello `2026-12-03T02:00:42.118738Z` follows the new provider start.

Receipt: `nmrnet-repro/tmp/20261203-014932-172394_qualification/result.json`.
The prior provider image was not inspectable and the attempted fresh before
snapshot was not written, so this receipt does not claim rollback-image retention
or fresh before/after equality. The old unresolved test still blocks optional
image pruning. No ProArt, CUDA, checkpoint or scientific-lock changes occurred.

### Shared deployment owner: public release qualified, consumer adoption underway

SDK source `c3564ff4` is pushed. Commits `c1d04130` and `476bba22` extract the
qualified Mol lifecycle into one host owner: same-process Bash cancellation,
checkout lease, private client, captured Compose, owned offline probes, provider
census and confirmed retirement, then up/down with retained mutation uncertainty.
Provider adapters retain Compose composition and scientific admission. The shared
service projection preserves actual execution restrictions and selected read-only
assets; external checkpoint volumes are inspected before worker creation and
mounted without population. Unrepresented protected GPU reservations refuse.

Focused evidence: 15 maintained lifecycle tests, eight service-projection tests,
nine extracted-archive tests and four actual Net role configuration probes. All
four real probes returned zero and exact retirement receipts; no running service
was stopped or changed. Independent lifecycle, grant-projection and release-note
reviews found no remaining blocker. Runtime package source is byte-unchanged from
0.12.7. Ruffer checker and formatter ran; unrelated generic-name findings remain.

Release 0.12.8 is public: source `c3564ff4`, package index `d992f124`. Full
qualification passed 1339 unit, 18 contract, 339 integration, 18 rebuilt-contract
and 303 native tests; anonymous readback verified all nine exact artifacts.
Net `db808e7` is pushed and locally accepted after ordinary public acquisition:
146 maintained image/operator tests passed; four final installed configuration
probes returned exact retirement receipts, then maintained `make up` returned zero.
The accepted Hello at `2026-12-03 03:01:25.707523+00` followed the provider start.
All five roles run with zero restarts; four configured healthchecks are healthy
(the provider has no healthcheck). Image IDs, four worker states, and all 27 other
container records are unchanged. The five peer adapters are also locally accepted, with evidence in
`moldetr-repro/tmp/20261203-021504-393981_assessment/assessment.json`.
Chef/Mol/SECS/Peak remote pushes remain approval-blocked; Magnet and Net are pushed.
Runtime package source remains unchanged. Evidence is in
`nmr-provider-tools/tmp/20261203-021524-666759_qualification/qualification.json`
and `nmr-provider-tools/release-artifacts/v0.12.8/`.

### Joint deployment-barrier correction

Magnet's former automatic `check-api` performed live signed Jobs discovery in
addition to startup admission. Its existing `validate-startup` command executes
the same configuration, credential, offering, Hello-input and SDK-policy admission
without the remote request. The shared offline deployment probe now uses that
command; `check-api` remains an explicit operator diagnostic. Fresh accepted Hello
is verified after startup. This removes remote API availability as a prerequisite
to safe local deployment without removing credential/configuration validation.
The first offline `check-api` attempt failed and retired before container census
or incumbent stop; it is retained as diagnostic evidence, not a successful rollout.

Five-provider receipt counts are Chef58, Mol62, SECS102, Peak2 plus actual three-role
image admission, and Magnet4 plus actual image admission. Each maintained up
returned zero, kept image IDs, and recorded a fresh Hello and zero provider
restarts. Each comparison covers the original neighboring container IDs; root's
concurrent Net qualification worker is separately identified, not silently omitted
from a whole-engine equality claim. These facts close shared deployment adoption,
not duplicated build ownership, capacity-request projection or protected GPU gaps.
