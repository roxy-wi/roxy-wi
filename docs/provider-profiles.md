# Native connection profiles

In **Admin → Connection profiles**, create a profile and choose its integration.
The purpose determines which field is encrypted and which clients may use the
profile. A native profile cannot be reused as a generic HTTP destination.
Profiles intended for system services require the root administrator, group 1
and the shared scope. Group administrators can assign only local credentials.

Choose a saved profile revision beside the owner under **Integration settings**.
Saving the assignment keeps the local settings intact. A later credential edit
does not silently rotate a running integration. Select the reviewed revision
explicitly. Disable a profile to stop new resolutions. Select local settings to
detach. Existing sessions may need a reconnect. Use the provider's own test
action for native protocols.

The cookie-authenticated management endpoint is
`GET /admin/connection-profiles/bindings`. Send a PUT with the returned
`provider`, `owner` and `current` plus `profile` containing `profile_id`
and `revision`, or null to detach. Stale writes return 409. Consumer groups
are derived from the session. Secrets are never returned by this endpoint.

The migration adds a nullable pinned revision to the reference table. Upgrade
all web, worker and scheduler processes before enabling assignments. Detach
before rolling back the adapters.


## Choosing adapters

Each consumer can be merged on its own once the shared profile foundation is
present. Install only the adapters in use. The provider selector discovers the
installed modules, and each server adapter registers its own ownership and
statistics capabilities. Detach profiles on a server and its S3, SFTP or Git
backup jobs before moving the server to another group. Deleting a server or
backup job releases its own bindings in the same transaction.

The external audit adapter also needs the audit export service. No other
consumer is required for it. If an adapter has already been enabled, detach
its profiles before removing its code.

Assignments use the owner identity from the catalog as well as the current
assignment's identity. Reload the catalog after a conflict. Background code
must pass its owning group explicitly; the default group is reserved for an
explicitly system-scoped operation.
