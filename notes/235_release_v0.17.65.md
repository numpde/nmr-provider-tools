# provider-core 0.17.65

Host image acquisition now gives imported OCI images a local name under
`localhost/nmr-provider-tools/input`. A Docker pull of the same registry
digest can coexist with the import even when their manifest IDs differ.
The SDK still verifies the registry digest and runs the imported image by ID.

After updating the host tools, run `make images/acquire` in each affected
checkout with its Docker context and network interface. If an earlier import
displaced a native Docker pull, repeat that pull once. Provider runtimes and
package locks need no changes.
