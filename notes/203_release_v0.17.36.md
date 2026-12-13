# provider-core 0.17.36

Updating host tools no longer makes every retained build ineligible solely
because its SDK release pin differs. The build request records the SDK recipes
and named-context contents supplied to its actual Bake graph. Current-image
selection uses the same environment-plan producer as a new build and compares
the complete graph and SDK inputs against that retained evidence.

Source, complete dependency locks, acquired base image, target platform and
producer outputs still have to match. Output tags and capture-directory names
do not affect compatibility. Context comparison includes permissions and empty
directories and propagates filesystem errors rather than treating them as an
empty context. Successful cleanup retains the small base observation required
for replay while continuing to release build payloads.

Named SDK contexts may select an authenticated release subtree. The whole
declared subtree is compared, without guessing which Dockerfile COPY statements
will consume its contents. A whole-release context remains conservative and
changes whenever any supplied file changes. The complete-environment builder
module is also compared conservatively as a whole.

Older build records without this input footprint remain ineligible. Their
evidence is not changed or backfilled. A subsequent qualified build creates the
required evidence through the ordinary build owner.

This is a host-tool update. Runtime dependency locks do not need changing solely
to adopt it. Package and host checks do not qualify scientific model execution
or activate a provider deployment.
