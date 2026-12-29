# provider-core 0.17.66

Providers withdraw availability before waiting for admitted Jobs to finish.
Status includes the last recorded Hello acceptance and preserves errors from
both inventory checks and cleanup. Status writes reject hard-linked files.

The host tools select missing deployment images from retained build records
and check their Docker engine and inputs. Commit public deployment settings
before qualification. Keep credentials and local trust files separate.

Update the host tools and provider runtime, then run the deployment build,
qualification and activation in that order. After the first successful
`make up`, containers mount a snapshot of the admitted settings. Pulling new
settings leaves existing containers on the previous snapshot across restarts.
To roll back, restore the previous settings in Git and run `make up` again.
Keep the snapshot store while containers use it.

Future host-only releases can retain this SDK and its package locks.
