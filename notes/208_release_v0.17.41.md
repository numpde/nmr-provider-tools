# provider-core 0.17.41

Image reuse now compares the generated Python installation inputs instead of
hashing the whole environment helper module. Changes to host review text or
selection helpers can leave an otherwise equivalent image eligible.

One installation plan supplies both the wheel and OS archive contexts and their
freshness evidence. It preserves exact requirement order, artifact identities,
file contents and permissions. Selection replays the plan from small retained
facts after the large build payloads have been released.

Older records without these facts keep the conservative module hash check.
Their missing installation order and archive selection cannot be reconstructed
after payload cleanup, so a changed helper can still require a rebuild for
those records.

Focused qualification covers writer output, retained-image selection after
cleanup, irrelevant helper edits, changed installation output and legacy
fallback. Provider runtime dependency selections are unchanged.
