# Provider core 0.12.6

The SDK now exposes `read_interpreter_endpoints` beside `InterpreterSettings`. It captures ordered endpoint TOML definitions and resolves sibling key/CA references without reading credential material. This extracts the existing Chef, Mol and Magnet scanner: one to four definitions, including hidden TOML files, at most 32 directory entries, and an independent 64 KiB limit per definition. Filename stems remain configuration IDs. A supplied `read_definition` callback can retain captured definition bytes; material capture and endpoint validation remain with `InterpreterSettings.from_config`.

Focused tests cover ordering, hidden definitions, independent size allowances, directory bounds before reads, invalid bytes, sibling escapes and absence of credential reads. Additional tests exercise the existing startup reader's file-kind, size and permission rules, including a bounded FIFO refusal.

The acquisition worker owner accepts an explicit numeric container UID:GID for commands that require a non-root execution identity. Omitting it preserves the mapped host-output identity. Online helpers keep their mapped identity, and the shared owner retains namespace grants, cancellation and retirement. The focused acquisition scope suite passed 47 tests, including invalid identity grants and existing cleanup boundaries.

Consumers adopt the published wheel through normal acquisition before removing their scanners. This release does not unify Net or Peak's distinct descriptor/material policies or change running providers, scientific dependencies or protected CUDA profiles.
