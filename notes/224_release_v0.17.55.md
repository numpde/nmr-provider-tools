# provider-core 0.17.55

Update the host tools for package selection and cleanup. Provider runtime
behavior is unchanged. The existing provider and delivery images can stay
in service.

An expired lock receipt can no longer block selection of a newer reviewed
stage. If an explicitly selected stage has expired, choose a retained stage
or run `make packages/stage` again. The current lock stays in place.

Successful package, deployment and image acquisition runs release their
private host tools after borrowers finish. Cleanup removes a private
Wheelhouse executable only when its recorded digest matches. The shared
wheel pool, release pins, reviewed lock and operation evidence stay available
under the existing retention policy.
