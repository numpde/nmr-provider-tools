# provider-core 0.17.40

Retained operation records now own completion ordering as well as scope matching.
Output selection, retention, image acquisition and reviewed lock choices use
the same completion-time ordering and deterministic run-name tie-break. Each
caller retains its own eligibility checks and fallback behavior.

Qualification covers equal completion times and fallback from a newer released
or retired image record to an older eligible build. This host-tool change
leaves installed provider runtime dependency selections unchanged.
