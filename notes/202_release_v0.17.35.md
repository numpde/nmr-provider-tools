# provider-core 0.17.35

Current-image selection now explains why retained successful builds cannot be
used. The operator error includes the selected profile, candidate count, current
host-tool release and a sorted summary of the first rejection for each candidate.
Reasons distinguish release mismatch, absent or released evidence, changed source
or recipe, dependency declarations and locks, and producer outputs. No successful
candidates is reported separately from changed inputs.

Selection policy is unchanged. Corrupt evidence and missing protected evidence
still fail at their existing readers. Candidates from another host-tool release
are skipped before their captured layout is read.

The same-release requirement remains necessary: current comparison canonicalizes
captured recipe paths but does not compare the captured shared recipe bytes or
regenerate and compare the full effective build plan across releases. Removing
the release check alone could therefore reuse an image after a build-relevant
SDK change. Safe decoupling needs those comparisons at the existing build owner,
not a parallel compatibility registry.

This is a host-tool diagnostic update. Installed runtime dependency locks do not
need changing. It neither rebuilds nor qualifies model images for deployment.
