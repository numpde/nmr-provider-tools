# provider-core 0.17.42

SDK receiving tests now consume the actual verified-upload snapshot APIs.
Acquired JSON and ZIP fixtures retain identity, digest, immutable-byte, source
lifetime and transport-retirement checks. Logical member names remain separate
from authored scratch paths.

The copied historical SECS archive reader and its archive-policy tests have been
removed. Archive admission, decoding and budget policy belong to nmr-input and
its own tests. SDK snapshot and collection tests continue to prove bounded reads,
identity checks before opening, descriptor closure and source integrity.

Runtime SDK behavior, dependencies and host-tool implementations are unchanged.
