# provider-core 0.17.24

The shared host tools now accept both mapping and list representations of
Compose service labels, including labels produced by nested service inheritance.
Status preparation and startup-intent fingerprints use one label reader;
literal values containing equals signs remain intact. Equivalent representations
produce the same operational requests and deployment identity.

This is a host-tool correction. Existing provider-core 0.17.23 runtimes already
contain the required operational probe and can remain installed. Scientific
runtime code, its package dependency requirements, data and operator limits are
unchanged; consumers can update the host-tool pin independently.

The acquisition bootstrap also adopts linux-idmap 0.3.7. Its identity probe
separates acquisition command time from bounded cleanup, so a cold engine is
not refused by the former shared five-second command allowance. Other bootstrap
packages retain their existing selections.
