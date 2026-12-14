# provider-core 0.17.45

Provider repositories using the shared deployment owner can run:

```sh
make qualify DEPLOYMENT=<name> DOCKER_CONTEXT=<context>
```

This runs the same immutable-image selection, domain admission and offline
startup probes as `up`. The selected deployment supplies its ordinary identity,
configuration, mounts and resource grants. Disposable probe workers retain
their bounded logs and retire through the existing operation owner.

Qualification stops before service inventory, recovery, retirement or Compose
startup. A successful inspection record describes the inputs observed during
that run. Ordinary `up` still repeats admission against its current inputs.
Compose rendering, scientific correctness and live API acceptance remain
distinct checks.

The shared command is available without provider-specific changes to deployment
callbacks. Provider runtime behavior, dependencies and scientific processing
are unchanged.
