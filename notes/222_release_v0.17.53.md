# provider-core 0.17.53

Update the host tools to protect future upgrades against interrupted or
concurrent finalization. Provider runtime behavior is unchanged. Existing
provider images and the shared delivery service can stay in place.

If the updater prints a `finish-update` command after acquisition has
stopped, run that command to resume. Before the selection changes, the
updater preserves incomplete files in the original operation record and
rebuilds from the verified local installation. After the change, it verifies
the selected files and completes the record without swapping back.

Only one finalizer can own an update at a time. If a second command reports
a conflicting lease, let the first finish and check its result. A retry
cannot mark the active update as failed.
