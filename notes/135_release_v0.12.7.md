# Provider core 0.12.7

`capture_interpreter_endpoint` exposes the existing SDK key and CA capture boundary as an immutable endpoint factory. `InterpreterSettings.from_config` uses the same function. A consumer that selects its proxy route after startup capture can replace that route on the factory without reopening credentials or duplicating material parsing. The canonical SDK limits and normalization are unchanged: 16 KiB for the header-safe ASCII key, trailing CR/LF removal, and 1 MiB for an optional CA file. Final conversation construction still admits transport and policy grants.

The host native supervisor now preserves explicitly ignored HUP, INT and TERM dispositions. Acquisition cleanup already ignores these signals while removing its engine resources; a nested native call must not rearm cancellation and interrupt that removal. Deadlines, ordinary cancellation handlers and restoration of caller traps remain in the existing owner. Regression coverage holds actual engine removal while repeated signals arrive and checks that retirement is published only after removal completes.

Consumers acquire the published release through their existing updater and dependency flows. This source change alone does not update provider images or running deployments, and does not change scientific dependencies or protected CUDA profiles.
