# Provider core 0.10.0

Providers can keep one scientific analysis open across inspection, corrected
input and execution through `AnalysisCalls`. The shared owner serializes calls,
releases consumed results and preserves the original submission and failure.
Closing seals further calls before waiting for active work. Confirmed start-window
expiry is distinct from calculation failure; uncertain work is never replayed.
Late failures remain available separately from settled reader cleanup.

`UploadWorkspace` now owns receipt validity against observed Upload membership.
Metadata changes, removal and reappearance invalidate cached selections without
discarding historical transfer evidence. `UploadFileSet` carries verified file
facts to the scientific worker and delegates byte, hash and descriptor checks to
the existing reader. Check the exact selection through the workspace immediately
before dispatch; the descriptor itself grants no lifetime extension.

`JobService` requires explicit recovery, delivery, Hello and stopping policies.
Existing callers must supply `execution_stopping`, `allowed_job_states`,
`delivery_retry_initial_seconds`, `delivery_retry_max_seconds`,
`observation_recovery`, `condition_recovery`, `new_hello_retry_policy`,
`on_hello_accepted` and `pre_start_delay_seconds`. Some accept explicit `None`,
but every argument is required. A consumer cooldown can delay discovery and
START without consuming an Attempt's
scientific deadline. Admission stop can remain separate from stopping admitted
science. `HelloService` supports publication-only providers through the same
provider lifetime and cleanup owners.

Requires Python 3.14 and nmr-diagnostics 0.1.1. Dependency selections and the
structured failure API contract are unchanged from 0.9.0.

The source-cache timer still requires a running provider. This version does not
guarantee cache expiry after provider death or while its event loop is frozen;
persistent shared storage requires a separate lifetime owner before that claim
can be made. No deployment or scientific-model change is included.
