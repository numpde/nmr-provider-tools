# provider-core 0.17.38

Invalid interpreter budgets now retain their approved setting name and constraint
through the existing protected diagnostic projection. Integer limits use the
existing `ValueRejected` type. Duration limits still use the native seconds
checker, with the policy field added at the interpreter owner and the original
cause retained.

Accepted values and `ValueError` catch compatibility are unchanged. Wrong-type
checks retain their existing `TypeError` behavior. The new diagnostic does not
format the rejected value, so a very large negative integer cannot obscure which
setting must be corrected. The generic regression covers all eight budgets,
actual failure projection and rejection before endpoint creation.

This runtime correction reaches a provider through its normal dependency
adoption and image rebuild. Updating host tools alone does not change an
installed runtime SDK. Scientific execution and deployment are not qualified by
the package release.
