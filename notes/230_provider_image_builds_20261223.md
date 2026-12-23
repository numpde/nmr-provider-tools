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
