# Provider image builds, 2026-12-23

## Local measurements

The initial runs used provider tools 0.17.60, Magnet 3533ff7c and NMRPeak
31ad77d. Each warm run repeated the same offline Make build and returned
the same image ID. Durations span the operation record through image capture,
excluding subsequent automatic retirement. The initial runs used the existing
engine cache. In particular, CHF reused the preceding HF install.

| Profile | Initial | Warm | Initial layer export | Platform wheel transfer on warm build |
|---|---:|---:|---:|---:|
| Magnet test | 33.6 s | 10.9 s | 4.2 s | 7.22 MB |
| NMRPeak test | 29.4 s | 13.7 s | 3.5 s | 7.22 MB |
| HF | 109.0 s | 13.8 s | 35.2 s | 339.25 MB |
| CHF | 20.3 s | 12.9 s | 0.1 s | 339.25 MB |
| CUDA benchmark | 374.6 s | 48.0 s | 195.2 s | 4.27 GB |

Read the final transfer event per BuildKit step in each build log. Progress
lines repeat cumulative bytes. The benchmark reused all 21 RUN and COPY
steps and spent 11.5 s transferring platform wheels. The remaining time
includes checking, capturing and projecting inputs. No layer export duration
was visible at BuildKit's displayed precision on warm runs.

The HF and CHF images shared their first 17 filesystem layers. The offline
`make tests/images/identity` probe kept the platform install cached across
portable and Debian changes, and rebuilt it when a platform wheel changed.
A Magnet source selection change also reused all three dependency steps.

## Magnet provider fix

Re-including entire model directories admitted runner checkpoints into the
provider COPY layer. Deleting the build tree in a later layer kept the bytes
in the image. Commit 30637a35 selects the package inputs directly. Source
transfer fell from 24.22 MB to 159 kB. The test image fell from 431.2 MB to
385.5 MB and the default provider from 308.9 MB to 263.3 MB by Docker image
inspection. All three entrypoints loaded with the client modules and solvent
vocabulary. The test image passed 52 unit tests and one contract test.

## Largest remaining duplication

The local engine initially reported 175.7 GB of images and 94.5 GB of build
cache. Those categories can overlap. Inspection of the existing Magnet E01,
E02 and G01 CUDA 13 images showed five shared base layers and three distinct
native installation layers of 5.65, 5.96 and 5.37 GB. These images were
already present, outside the five timed builds.

For distribution files larger than 1 MB with SHA-256 RECORD entries, hashing
the actual installed bytes matched 138 paths across all three images. They
totaled 4,866,338,279 bytes per image. The two extra copies represent 9.73 GB
of logical file content. Physical savings depend on compression and cache
retention. Separately, the current locks share 32 platform wheels totaling
2.805 GB by filename, digest and local archive size.

The next experiment should isolate the common CUDA and Torch wheels within
the existing verified installation plan. Compare three full builds and a
single-model dependency update. Require identical selected packages, working
imports and measured disk savings before changing the shared build recipe.

## Repeated measurements and package equivalence

With Magnet 30637a35, NMRPeak 31ad77d and host bundle 0.17.60, three
consecutive rounds reused every RUN and COPY and returned one image ID per
profile. The local Linux amd64 engine used Docker 29.10.1, Buildx 0.39.1,
overlayfs, 12 CPUs and 58.8 GB of memory. One-minute host load at launch
ranged from 1.47 to 8.46. Other work ran concurrently. These are observed
ranges on a warm engine, with no claim of isolated throughput or cold speedup.

| Profile | Round 1 (s) | Round 2 (s) | Round 3 (s) | Image SHA-256 prefix |
|---|---:|---:|---:|---|
| Magnet test | 11.4 | 17.8 | 11.8 | a52d33f018af |
| NMRPeak test-runner | 13.0 | 11.9 | 10.8 | f5270d9dc8fe |
| HF | 12.9 | 13.0 | 13.9 | 9d348b8ce745 |
| CHF | 13.2 | 13.3 | 18.3 | 11748e0205fd |
| CUDA benchmark | 39.9 | 41.3 | 50.1 | 856550bf4f3b |

Run the following from the parent of the checkouts with the locked pools
and base images already acquired. Use the same engine throughout.

```sh
for round in 1 2 3; do
    for pair in magnet-deploy:test nmrpeak-repro:test-runner nmrpeak-repro:hf-runner nmrpeak-repro:chf-runner nmrpeak-repro:benchmark; do
        make -C "${pair%:*}" build PROFILE="${pair#*:}" DOCKER_CONTEXT=science WHEELHOUSE="$HOME/Downloads/wheelhouse" || exit 1
    done
done
make -C nmr-provider-tools tests/images/identity DOCKER_CONTEXT=science
```

For each completed build, subtract the UTC timestamp in the run name from
`completed_at` in `images.json`. Compare immutable IDs there and the CACHED
markers in `logs/build.log`. For layer sharing compare ordered RootFS.Layers
from image inspect, pairing nonempty history sizes in base-first order.
For installed duplication, enumerate distribution files with importlib.metadata,
skip symlinks and files of at most 1,000,000 bytes, then intersect the relative
path, actual file SHA-256 and size across the three runners.

A separate local checkout rebuilt Magnet 3533ff7c with only the output tag
namespace changed. For each original and current image pair, compare the
installed files of all distributions whose names start with magnet, excluding
dist-info and bytecode. SHA-256 matched for every path, 57 files in the test
image and 53 files in each default, G01-local and ProArt provider. This checks
the full installed application payload in addition to the entrypoint probes.

## Matched Magnet rebuilds

The follow-up used host tools 0.17.61 in one isolated Magnet checkout.
Compare the provider ignore rules from 3533ff7c and 6ee4e4d6. Use the same
test image tag in both arms, separate from development tags. For each pair,
append the same new comment to the E02 client module in both arms, changing
the comment between pairs. Run each offline test build twice before switching.
Only the model and product copies and application install missed cache on
the first build of each arm. All dependency layers stayed warm. Every repeat
reused all steps and returned the same image ID as its preceding build.

| Order | Original edit / repeat (s) | Revised edit / repeat (s) | Layer export on edit, original / revised (s) |
|---|---:|---:|---:|
| Original first | 14.4 / 11.0 | 14.5 / 10.5 | 0.6 / 0.1 |
| Revised first | 15.4 / 10.8 | 14.6 / 10.4 | 0.8 / 0.1 |
| Original first | 14.8 / 10.5 | 14.5 / 10.8 | 0.6 / 0.1 |

One-minute load at launch ranged from 1.81 to 4.90. End-to-end times
overlapped. The largest consistent effects were the context reduction
(24.22 MB to 159.31 kB with the comment) and shorter layer export.

For the first pair, sum the compressed layer sizes in the OCI manifest
from each Docker image save. The first 13 layer digests matched. The model
layer fell from 21,007,425 to 28,890 bytes. Total compressed layers fell
from 116,283,666 to 95,304,404 bytes. Docker image inspect reported
431,176,673 and 385,473,952 bytes respectively. These measurements describe
an image and its export. They cannot predict freed filesystem blocks while
the engine retains shared content, build cache and other tags.

An isolated BuildKit copy probe selected identical trees with the 30637a35
and 6ee4e4d6 rules. Adding a runner checkpoint kept the copy cached. Editing
a client invalidated the copy and changed only that file. The four final
Magnet profiles built offline, and the test image passed 52 unit and one
contract test.

For comparison, the first repeated NMRPeak builds transferred 99.75 kB
(HF), 101.12 kB (CHF) and 117.56 kB (benchmark) in their main source
contexts. Separate upstream contexts each transferred less than 0.5 MB
per step. The test runner had no application copy. The dominant recurring
benchmark input was the 4.27 GB platform wheel context.

## Offline replay without layer cache

For Magnet test, retain the source, Dockerfiles, installation plan, wheel
and Debian contexts and Bake plan captured by Make. In a disposable copy,
point the plan at those retained paths, assign an isolated output tag and
give the recorded base image a local tag. Check its digest in the build log.
Use the original ignore file once and the revised file twice, leaving the
client unmodified. Run Bake with `--no-cache --load --provenance=false`,
network disabled and pull disabled. Only the pinned base was cached. All
install and copy steps ran in each trial.

| Ignore file | Docker image save (bytes) | Allocated 512-byte blocks | Export (s) |
|---|---:|---:|---:|
| Original | 116,317,184 | 227,192 | 2.9 |
| Revised | 95,338,496 | 186,216 | 3.1 |
| Revised repeat | 95,338,496 | 186,216 | 3.0 |

The two revised archives each used 20,979,712 fewer bytes on the local
filesystem, measured with stat. This measures standalone export storage.
All 57 application files matched across all three installs.

The two revised images had distinct IDs. Comparing all 12,255 entries by
layer and path found identical path sets, modes, ownership and file types.
There were 3,294 differing modification times. Of the 812 entries with
different content, 810 were Python bytecode files whose bytes matched
after excluding the 16-byte header. The remaining two were the dynamic
linker auxiliary cache and the dpkg log. Warm-cache ID reuse therefore
does not establish byte-identical independent builds.

After removing ten isolated measurement tags, Docker reported 547 images
instead of 551 and 175.6 GB of image data instead of 175.9 GB. Build cache
stayed at 108 GB, with the reclaimable portion rising from 33.08 GB to
33.42 GB. The four development tags still resolved. Removing the tags
changed Docker's accounting while cached content remained. No shared cache
was pruned, and these engine totals cannot establish physical space freed.
