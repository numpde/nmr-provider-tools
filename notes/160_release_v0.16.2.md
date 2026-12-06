# SDK 0.16.2

Parallel test workers preserve their parent interpreter's options through CPython's existing child-process option projection. A lane that admits a standalone artifact through `PYTHONPATH` keeps that import path; isolated `-I` and no-site `-S` parents keep their restrictions. Bytecode remains disabled. The runner no longer forces isolated mode on every child, which prevented Tool artifact tests from running in parallel.

Two regressions cover a read-only ZIP admitted by a no-site parent and the same ZIP excluded by an isolated parent. Existing module cancellation and result reporting remain with the shared runner. Three unused image-inspection facades are removed; actual combined identity/label and identity/platform consumers remain unchanged.
