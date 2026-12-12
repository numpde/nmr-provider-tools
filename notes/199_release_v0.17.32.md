# provider-core 0.17.32

The process member resolver supports contribution classes and named module-level
factory functions. It refuses anonymous factories before worker acquisition,
alongside local definitions, and explains how to supply an importable member.

Acquisition path admission declares its existing `PurePosixPath` return type,
matching the path operations used by manifest and archive consumers.

JSON payloads that exceed interpreter numeric or nesting limits remain input
rejections. Their original causes stay attached, so a parser limit does not
become an operational decoding failure.
