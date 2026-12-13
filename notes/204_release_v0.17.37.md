# provider-core 0.17.37

Package capture no longer changes its caller's working directory. The shared
test owner sometimes captures a complete environment from its temporary source
copy. Changing the operation shell into that copy left later reporting and
automatic image retirement with an invalid directory after successful cleanup.

The capture owner now passes its canonical source, run and wheel-pool paths
without changing ambient directory state. Supported operator inputs are already
resolved before capture. The generic regression removes a different captured
checkout and verifies that a subsequent child retains the caller's directory.

This host-tool correction preserves the primary operation result, cleanup
ownership and transparent reporting of independent retirement failures. Runtime
SDK dependencies do not need upgrading solely for this change. It does not
rebuild or qualify scientific model images or activate deployments.

The supported nmr-input operator lane passes under host 0.17.37 and its automatic
image-retirement operation succeeds after the captured test source is released.
Native NMRNet and SECS installed-command checks also complete their automatic
retirement under the corrected host release.
