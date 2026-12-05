# nmr-diagnostics 0.1.2

Long literal diagnostic messages now reserve space for their truncation marker within the existing 8,192-character capture and codec limit. Previously, capture could produce a message that its own codec rejected, losing useful evidence at the next transport boundary. Exact-bound literals remain unchanged; oversized literals retain a bounded prefix and explicit marker.

Capturing more than eight exception notes now marks the snapshot as reduced. The first eight notes keep their existing external classification, and the omission flag survives encoding and decoding. This flag still does not assert that every other bounded field is complete.

The private codec schema, diagnostic identities, source origins and disclosure defaults are unchanged. Regressions exercise actual exception and observation producers, ASCII and Unicode literal boundaries, redaction, codec roundtrips, note limits and public projections. The normal release lane verifies both the issued wheel and the source distribution through installed-package tests.

Consumers must acquire and qualify this version through their normal dependency workflow. Publication alone does not update the SDK's installed dependency or running providers.
