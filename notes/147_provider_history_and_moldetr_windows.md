# Provider history and MolDeTr centre windows

2026-12-04. Current local CPU deployments only.

## Behaviour

The successor interpreter model initially receives the existing SDK history
catalogue. It can request the admitted explanation from a previous model through
`read_interpretation_records`. Private cause graphs and arbitrary tool arguments
do not become history records. Configured credentials are screened by the
existing SDK owner. The shared regression and all six product-binding regressions
exercise this separation using controlled endpoints; no external model replay or
new live API Job was used.

MolDeTr now accepts a central chemical shift in ppm. For example, a Job can ask
for the multiplet centred at 7.25 ppm and identify the spectrum's 400 MHz
frequency. The interpreter constructs a `CenterWindow`; preparation derives its
6144 samples at 5.12 points/Hz. The first and last sample positions are
`centre +/- 6143 / (2 * 5.12 * frequency_mhz)`. Interpolation uses measured
coverage only, with zero padding outside it. The centre must remain within the
source and at least two grid sites must be supported; preparation never shifts
the requested centre to fit the source.

An explicitly requested interval remains supported. The interpreter retains an
exact quotation from the Job before dispatching that mode. This checks literal
provenance; choosing the requested bounds is still the interpreter's semantic
task. Existing explicit linear sampling and complete `as_stored` grids retain
their numerical behaviour. The real worker test submits the new centre variant
before checking the unchanged exact stored-grid prediction oracle.

## Maintained lane results

| Provider | Source commit | Executed focused validation | Normal deployment record |
|---|---|---|---|
| Chef | `2a1cc672` | 34 provider adversarial tests | `chefnmr2-repro/tmp/20261204-073659-432931_deployment/deployment.json` |
| Mol | `a76ab540` | 11 provider, 81 unit, 3 installed model/SDK-worker tests | `moldetr-repro/tmp/20261204-074202-427067_deployment/deployment.json` |
| SECS | `52e524ca` | 95 provider tests | `secs-repro/tmp/20261204-073103-206376_deployment/deployment.json` |
| Magnet | `00a75bbd` | 10 scientific-application tests | `magnet-deploy/tmp/20261204-073354-131961_deployment/deployment.json` |
| Peak | `c50661b0` | 13 input-interpreter tests | `nmrpeak-repro/tmp/20261204-073805-116946_deployment/deployment.json` |
| Net | `4ab2170f` | 279 installed SDK consumer tests | `nmrnet-repro/tmp/20261204-072823-988467_deployment/deployment.json` |

Mol's test-only successor `7722c0e` also sends the prepared centre request through
the actual inference process. Its nonempty predictions have finite ppm values
inside the derived endpoints. The existing exact stored-grid oracle and all
three model/SDK-worker cases still pass. The running source remains `a76ab540`;
the test-only successor required no new deployment.

The SDK history regression is in `5aeadcf3`; its maintained parallel interpreter
lane passed 55 cases. This is separate from release qualification.

## Current follow-up

SDK 0.15.4 is public from source `f8f9caf1`, with immutable package-page commit `454facc1`. Fresh qualification passed 1421 unit, 18 contract, 352 integration, 18 rebuilt-package contract and 319 native tests. Its functional correction keeps a raw model report's text EXTERNAL in the generic evidence path while preserving the exact history claim, original cause and location. The regular provider acquisition/adoption step is in progress; the earlier local rollout observations below remain a dated baseline.

The remaining product conformance work joins real interpreter refusals to each provider's SDK service and durable handoff, rather than injecting a prebuilt failure. Durable local handoff acknowledgement permits the next Job to proceed. Remote terminal delivery remains asynchronous and has its own SDK-owned acknowledgement/uncertainty tests; it must not become a new global admission barrier. Unknown native retirement must retain its original owner and prevent unsafe scientific reuse. An ambiguous remote acknowledgement must retain delivery evidence and must never cause scientific recalculation.

## Coordinator observations

These are manually documented readbacks collected after the normal deployment
lanes completed. They are not generated deployment receipts. The lanes' own
`deployment.json` files and command logs retain their original contents.

| Provider | Installed SDK | Read-only directory observation: accepted Hello (UTC) | Native lifetime observation |
|---|---|---|---|
| Chef | 0.15.3 | `2026-12-04T07:37:16.828155Z` | Scientific worker identity, image and start unchanged |
| Mol | 0.15.3 | `2026-12-04T07:42:20.855310Z` | Both worker images and containers replaced for the changed wire contract; checkpoint mounts unchanged |
| SECS | provider 0.15.3 | `2026-12-04T07:31:23.735740Z` | Worker identity, image and start unchanged; localhost mock-index scope |
| Magnet | 0.14.0 | `2026-12-04T07:34:14.547070Z` | E01/E02 identities, images and starts unchanged |
| Peak | 0.14.0 | `2026-12-04T07:38:29.164168Z` | HF/CHF identities, images and starts unchanged |
| Net | 0.15.3 | `2026-12-04T07:28:38.542466Z` | Three native identities, images and starts unchanged |

The readbacks also found the providers running with restart count zero, and
installed changed-module hashes matched their committed source. Each Hello
timestamp follows that provider's new start. These observations qualify the
specific local adoption checks, not a fleet-wide soak or live Job conformance.
There was no ProArt activation, CUDA change or model asset replacement.

Hand-written acceptance/Hello/source JSON supplements were mistakenly placed
inside the completed deployment records. They have been removed. Operational
observations belong in source notes such as this one; files presented as lane
evidence must be emitted by the maintained lane. Automatic readbacks and durable
lane logging remain tracked in note 141 and do not justify another release on
their own.
