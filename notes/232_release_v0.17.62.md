# provider-core 0.17.62

When two installations discover the same Job, the service that receives
a confirmed `job_already_attempted_by_provider` response retires its session
and continues polling. An earlier unanswered START still holds the claim.
Other START failures retain their original cause.

Before enabling parallel polling, deploy the API with serialized automatic
START and per-credential Hello announcements. Give each installation a
distinct signing credential under the same provider identity.
