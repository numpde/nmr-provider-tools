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

Supply `DOCKER_CONTEXT` and `WHEELHOUSE` on the Make command line. After
`images/acquire` and `packages/tool PROFILE=checker`, use the standard workflow.

```sh
make packages/acquire PROFILE=checker DOCKER_CONTEXT=generic WHEELHOUSE="$HOME/Downloads/wheelhouse" NETWORK_INTERFACE=system
make packages/check PROFILE=checker DOCKER_CONTEXT=generic WHEELHOUSE="$HOME/Downloads/wheelhouse"
make build PROFILE=checker DOCKER_CONTEXT=generic WHEELHOUSE="$HOME/Downloads/wheelhouse"
```

The checker uses the [same Debian workflow](../../README.md#debian-dependencies)
as providers. The pinned host release supplies the wheel for isolated installer
tests. Update that pin when changing the installer release.
