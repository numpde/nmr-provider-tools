# Repository checks

Ruffer owns Python formatting and portable lint rules. The repository does not
maintain a second copy of those detectors. Its `ruffer.toml` contains the local
Ruff policy.

The offline repository lane checks this SDK's release integrity, source and
container grants, explicit engine selection, host bytecode and cleanup behavior,
example composition, and supported operator commands:

```sh
make tests/repository DOCKER_CONTEXT=science
make tests/repository TEST_PATTERN=test_launcher.py DOCKER_CONTEXT=science
make tests/repository/quality DOCKER_CONTEXT=science
make tests/unit/diagnostics DOCKER_CONTEXT=science
```

The `quality` subset contains repository-specific contracts. Diagnostics unit
tests exercise the shipped `nmr-diagnostics` package, including its privacy and
projection behavior. Portable source inspection belongs to Ruffer.

These commands use the prepared, fingerprint-verified checker without network
access, a Docker socket or writable host source mounts. Checkout control,
credentials, release artifacts and retained operation inputs stay outside its
source grants. Failures retain a nonzero status and their operation logs.

If the checker is missing, use the preparation sequence in `make help`:
`checks/prepare` acquires dependencies, and `checks/image/build` builds offline
from the prepared bootstrap and wheelhouse. Editing checker source does not
require rebuilding its environment image.
