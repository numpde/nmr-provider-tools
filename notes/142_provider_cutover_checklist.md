# Six-provider host-workflow cutover: completed scoped record

Owner: session 01a232ca-ba9c-7ac1-86b3-b88176d1317b.
Partner: session 01a23512-f212-70a3-897c-3836721a576e.
Started: 2026-12-02. Check items only with recorded evidence.

## Completion contract

All six providers use the released shared host workflow implementation. SDK
owns supported infrastructure; nmr-input owns applicable spectral decoding.
Provider repositories retain science and configuration. Every supported
generated-output workflow has one complete producer-to-consumer path, dated
tmp records, actual-output suggestions, safe borrowing and scheduled retention.
Cutovers delete displaced implementations, aliases and fallbacks in the same
slice. Historical state is not a migration prerequisite. Genuine SDK limits
are documented without compatibility machinery or weakened science contracts.

## Ownership and order

- [x] Set long-term goal and send nonoverlapping ownership to partner.
- [x] Confirm current commits, dirty paths and running operations once.
- [x] Root: complete NMRNet workflows and local deployment verification.
- [x] Partner: complete Chef, MolDeTr, SECS, Magnet and NMRPeak workflows.
- [x] Use independent read-only auditors and disjoint tests in parallel.
- [x] Freeze each tested source slice; no launcher edits during running tests.

## NMRNet

- [x] Recheck prepared CPU image and actual local lifetime configuration.
- [x] Cut over local stack through maintained Make deployment owner (2026-12-02 14:20 UTC, command exit 0).
- [x] Verify accepted Hello, actual image/arguments, and stability across two
      former 670-second periods; preserve per-operation limits.
- [x] Complete baseline preparation, run and parity artifact chains (9eae5e0 pushed).
- [x] Select preparation once and copy exact regular inputs under run lock;
      reject symlink escapes; retain partial outputs on failure.
- [x] Replace identical local native helper with archived owner, retaining
      genuinely different cancellation policies.
- [x] Inspect active Make callers for remaining obsolete artifact paths;
      move generated outputs, preserve durable scientific input locations.
- [x] Port stale mechanism tests to current contracts; preserve cancellation,
      privacy, scientific results and unresolved-effect assertions.

## Partner's five providers

- [x] Chef: close weights, ANTLR and build output consumers.
- [x] MolDeTr: close weights/build consumers and selected-image capacity facts.
- [x] SECS: close fixture, candidate and qualification consumers; do not move
      mounted model assets as incidental cleanup.
- [x] Magnet: close lock, acquisition, upstream and test-image workflow owners.
- [x] NMRPeak: close any incomplete scanner cutover with shared uncertainty
      handling; record the InterpreterSettings retirement-recovery limitation.

## Common acceptance, recorded separately for each provider

| Provider | Active workflows complete | Old machinery removed | SDK/input ownership | Focused tests | Timer/output selection | Commit + source sync |
|---|---|---|---|---|---|---|
| Chef | peer verified | peer verified | duty-specific audit | b9e99b4; 63 operator + cached build | enabled/shared helper | pushed + PA source synced |
| MolDeTr | peer verified | peer verified | duty-specific audit | 20cf9b4; 55 operator + provider build | enabled/shared helper | pushed + PA source synced |
| SECS | peer verified | peer verified | duty-specific audit | 8076f39; 87 deployment + 2 acquisition | enabled/shared helper | pushed + PA source synced |
| Magnet | peer verified | peer verified | duty-specific audit | de946ec; 151 repository + test build | enabled/shared helper | pushed + PA source synced |
| NMRPeak | peer verified | peer verified | duty-specific audit | 164cacb; 119 repository; Settings recovery deferred | enabled/shared helper | pushed + PA source synced |
| NMRNet | closed, including weights + baseline | archived native owner; no active fw .work paths | SDK host + native process owners; scientific adapters retained | 74f0769; 148 image/archive, 59 baseline, 78 operator; real offline archive proof | enabled/shared helper; actual outputs selected | pushed + PA source synced |

- [x] Verify date-first outputs and suggestions from successful actual outputs.
- [x] Verify exact selection, cleanup-safe borrowing and honest uncertainty.
- [x] Verify image retirement guard and enabled timer use shared implementation.
- [x] Remove local infrastructure already naturally owned by SDK/nmr-input.
- [x] Document concrete unsupported duties; version equality alone is not proof.
- [x] Audit integrated diffs for necessity, ownership, failure and mechanics.
- [x] Run affected maintained tests and one final acceptance pass; distinguish
      historical diagnostics and unrelated lint from current results.
- [x] Commit explicit coherent slices, push and source-sync ProArt.
- [x] Verify source identity and preserve original Chef CUDA edit and ProArt
      SECS submodule edit. No ProArt service changes or credential changes.
- [x] Report local activation separately from source readiness, with remaining
      deferred limitations explicit. Mark goal complete only against this list.

## Scope discipline

No historical operation reconstruction, new artifact manager, compatibility
aliases, speculative framework, global prune, model downloads or incidental
credential migration. Preserve required assets and unresolved evidence in place.
Any new shared mechanism must replace an identified current responsibility.

## Current evidence

Local NMRNet cutover: `nmrnet-repro/tmp/20261202-142006-011261_deploy/` retains command log and exact post-start public state. Prediction image `7653a392...f362fb`; provider image `a5fa232b...3251c`. API Hello accepted 14:28:38 UTC; all five service identities/start times unchanged and restart counts zero at 14:43:59 UTC, over 1,340 seconds. See logs/stability.json. The same lifetime-qualified images and commands were preserved during the later asset-path cutover below.

All six local pins and source manifests were reverified after the final cutover; HEAD equals origin/main for all six. The five-peer source claims were independently spot-checked. The only local dirty file is the original Chef CUDA edit. ProArt source synchronization is complete; its effective NMRNet Compose plan is exactly unchanged.

Baseline source proof: commit `9eae5e0` pushed; 53 launcher, 31 preparation, 11 result tests pass; final helper boundary checks 9 pass. Actual preparation published `tmp/20261202-143332-291169_baseline-prepare/` with original scientific receipt and seven files. Native-helper direct-source cutover committed and pushed as 3585eb5: 78 operator, 83 image/client and 11 host checks pass; actual baseline preparation also passed through the archived native owner. Client fixture closure is committed as 194a4e8, with all 109 tests passing before the later asset scope expanded this lane to 148 tests.


## Final fw cutover and bounded evidence

- NMRNet source: `74f07694b66c4e4faa148d2bda428f40ac04254d`, pushed and source-synced to ProArt.
- Maintained `make down` and `make up` completed on fw. Existing assets moved by a same-filesystem rename to `data/prepared`; all 25 entries retained their SHA-256, device/inode, mode, owner, group and size. No download or re-extraction occurred.
- At 15:41 UTC the same five image IDs and command vectors were running, with zero restarts and all four configured health checks healthy. The API accepted a fresh NMRNet Hello at 15:45:08 UTC. The earlier observation over two former 670-second periods proves the unchanged lifetime code; this is not a claim of a second soak after the path move.
- Sixteen other fw provider containers retained their exact identities, states, restart counts and health. No credentials or CUDA files were changed.
- Final runtime evidence: `nmrnet-repro/tmp/20261202-154049-665633_deploy/`, including asset inventory, prior lifetime proof, fresh Hello, other-provider equality and the six active/enabled archived-helper timers.
- Current source/test evidence: `nmrnet-repro/tmp/20261202-152855-394371_qualification/logs/cutover-validation.json`. Final counts are 148 image/archive/client, 59 baseline and 78 operator tests, plus four pure reference-boundary tests and eleven checks against the actual reference receipt. Actual offline ZIP verification, inspection and extraction passed with the mapped owner. Historical failed test iterations remain separately identified.
- The parity reference packet and numerical tolerances are unchanged. Fresh execution provenance is retained while every scientific receipt field remains bound to the original reference hash; malformed or noncanonical receipt bytes are refused.

## Explicit scope and SDK limits

The common host foundation is the same pinned 0.12.2 source archive in all six repositories. Runtime SDK version equality is not an acceptance claim: existing CPU/native ABIs and user-owned CUDA work remain intact. Source acquisition, process lifetime and artifact retention use their shared owners; scientific models and decoding contracts remain with the scientific owner.

MolDeTr and SECS use nmr-input for their uploaded spectral-source decoding duty. Chef, Magnet, NMRPeak and NMRNet retain their typed/prose/molecular input adapters; no spectral decoder is installed merely to make dependency lists look equal.

NMRPeak's attempted `InterpreterSettings.new_interpreter()` adoption remains deferred: the pinned managed interpreter caches a failed retirement task and prevents the same held owner from retrying cleanup. The existing raw shared-interpreter API preserves that recovery contract. Evidence is retained in `nmrpeak-repro/tmp/20261202-113212-022867_qualification.failed/`; the recovery regression remains in `tests/unit/test_shared_interpreter_adapter.py`. No compatibility wrapper or weakened retirement assertion was introduced.

SECS localhost remains the configured mock-index deployment; this work does not claim full-index or new scientific Job qualification. No new model downloads, numerical qualification or API Jobs were added in the final closure. Historical whole-repository lint diagnostics are not represented as green by these focused results.

ProArt received source only. Its existing NMRNet model paths are explicit read-only binds in its deployment overlay, and the effective Compose plan before and after the pull is exactly equal. Its physical `.work/prepared` asset location has not been migrated: that requires a separately authorized ProArt service cutover. This is saved deployment state, not an alternate lookup or compatibility controller. Durable model assets remain outside bounded tmp cleanup on both hosts. Historical evidence and genuine unresolved operations were not reconstructed or falsely marked settled.

Final ProArt readback retained in `nmrnet-repro/tmp/20261202-154049-665633_deploy/logs/proart-final-runtime.txt`: 24 containers, all start times predating this cutover. The peer previously checked exact before/after runtime equality during source synchronization, but that comparison baseline was not persisted; the final snapshot is not a new exact-baseline comparison or production qualification. No ProArt service commands were issued.
