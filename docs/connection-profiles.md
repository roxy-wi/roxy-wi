# Shared connection profiles

Open **Admin area → Connection profiles** and choose **+ Add** below the list.
Choose a transport, then enter an HTTPS URL or a host and port. Expand
**TLS certificates** to configure a custom CA or a client certificate and key.
Use the **⋮** menu on a saved profile to edit it, test an enabled connection
or delete an unused profile.

Profiles belong to one group; a super administrator can also create a profile
shared across groups. Operators can list profiles available to their group.
Group administrators can manage their group's profiles, while shared profiles
are managed by a super administrator.

The supported transports are TCP with TLS (the default), plain TCP, UDP and
HTTPS. HTTP Basic, Bearer and API-key authentication are available for HTTPS
receivers. TCP/UDP syslog has no generic username/password login. Both TLS
transports support a custom trusted CA and a client certificate/private key for
mutual TLS. A client certificate can also be combined with HTTPS authentication.
Server certificate and hostname validation remain enabled. TLS failures never
fall back to plaintext.

For TCP consumers the profile also specifies octet-counting or newline framing.
The connection checker itself sends no application message on TCP. UDP cannot
prove connectivity or delivery, so its check reports **unverified** and sends no
test datagram. HTTPS checks issue a single HEAD request with the configured
authentication, without following redirects or publishing the response body.
A receiver may support event POST requests while rejecting HEAD; its response is
shown without claiming that an audit event was accepted or archived.

## Credentials and revisions

Credential and PEM fields are encrypted with the same configured Fernet key
used by Roxy-WI credentials. Every process consuming a profile must have the
correct deployment key. Secrets are never returned by the profile API. The UI
shows only whether each field is configured. Leave a field empty when editing
to preserve its value. Use **Clear saved value** to remove a saved PEM value.
Removing a required password or token also turns off the corresponding HTTPS
authentication method. If you change authentication or turn off TLS, review
and confirm the list of incompatible saved credentials before saving.
Changing the destination or authentication identity
(host, port, full HTTPS URL, transport, username or API-key header) also requires
re-entering or clearing retained passwords, tokens and client certificate/key
material; a hidden credential cannot be silently redirected to a new target.
Renaming a profile or changing its timeout/framing keeps compatible credentials.

Saving uses an optimistic revision check to prevent overwriting another edit.
Each revision preserves its settings and encrypted credentials for consumers
that pin a revision. Disabling a profile prevents resolving any of its revisions.
A profile registered as in use cannot be deleted; disable it instead. Existing
references must be released deliberately by their owning integration. The
credential-key rotation command includes both current and historical profiles.
Owned profiles hold a restricted reference to their group: retire their consumer
references and delete the profiles before deleting that group. This prevents a
new group reusing an old numeric ID from inheriting hidden credentials. Refused
group deletion leaves its OIDC mappings, membership and settings intact.

This change provides reusable connection storage and connection checking.
Integrations bind their use through the backend adapter; it does not silently
replace existing SSH profiles, notification settings or webhook credentials.

## Backend integration

`app.modules.integrations.connection_profiles.resolve(profile_id, group_id,
revision=...)` returns a `ResolvedConnection` for a trusted backend consumer.
Always derive `group_id` from the authenticated request or authorized task, not
from an untrusted request field. Credentials are excluded from its repr, but
callers must still avoid serializing the credentials dictionary into logs.

Use `bind_use(profile_id, group_id, consumer=..., consumer_id=...)` in the same
transaction that persists a consumer reference. This serializes against profile
deletion, checks visibility and returns a resolved connection with the selected
revision and a separate assignment ID.
Use the consuming group even for a shared profile. The combination of group,
consumer and consumer ID identifies one reference. Rebinding only moves that
reference. Release references before retiring their group.
Keep the `assignment_id` returned by `bind_use()`. For a queued or retryable
release, call `unbind_use(profile_id, group_id, consumer=..., consumer_id=..., assignment_id=assignment_id)`.
A stale release must not remove a later binding to the same profile.
Omit the assignment ID only for immediate cleanup inside the transaction
removing the consumer. A rollback restores the reference. Disabled profiles
can still release references.
Do not grant callers a public endpoint that simply exposes `resolve()`.

An integration must choose explicitly how queued work uses revisions. Updating
the profile must not silently redirect already queued events to another receiver.
This API preserves revisions; the consuming integration owns retry/requeue policy.

## External audit integration

[External audit receivers](external-audit.md) can select a profile instead of
manually entered connection settings. Review the destination and revision.
A global receiver requires a shared profile. Ordinary edits keep the approved
revision until an administrator explicitly selects a new one. Queued deliveries
keep their original receiver revision unless the administrator requeues them.

Managed feeds, Change Center webhooks and CertWarden retain their own settings.

## HTTP management API

The browser uses interactive cookie authentication and CSRF-protected
`/admin/connection-profiles` endpoints. Header-only or mixed Authorization/cookie
identities are rejected on this management surface. GET lists visible metadata. POST creates a profile, PUT on `/<id>`
updates it and DELETE on `/<id>` removes an unused profile. Updates and deletes
require the current revision. POST on `/<id>/test` checks a saved, enabled profile.

Creation and update accept a flat document such as:

```json
{
  "name": "Central audit",
  "group_id": 1,
  "transport": "https",
  "url": "https://audit.example.test/events",
  "auth": "bearer",
  "secrets": {"token": "SUPPLY_THE_RECEIVER_TOKEN"}
}
```

For updates include `revision`. The `secrets` object is a write-only patch;
`clear_secrets` is an explicit list of fields to remove. Neither is a public
response field. Public responses contain a `settings` object and boolean
`configured` flags. Group scope 0 is reserved for shared profiles.

Connection checks are administrator actions because they open an outbound
connection to a chosen destination. They resolve and validate all DNS addresses
before connecting to a pinned address, reject link-local/metadata, multicast and
unspecified destinations, and do not use ambient proxy settings. Intended private
and loopback receivers are supported. The socket timeout is shared across address
attempts; native DNS resolution also depends on the deployment's resolver timeout.

## Validation

Focused product tests cover group/role isolation, secret preservation, encrypted
storage, key rotation, revision conflicts, deactivation, use references and
invalid input. Loopback TLS tests verify actual Basic/Bearer/API-key headers,
untrusted-certificate rejection and credential isolation on redirects. Browser
tests exercise creating, editing and checking a profile without reading its
password back, plus safe rendering of names.

```sh
python -m pytest tests/product/test_connection_profiles.py \
  tests/integration/test_connection_profile_transport.py \
  tests/security/test_secret_rotation.py -q --no-cov
ROXYWI_TEST_BROWSER=1 python -m pytest \
  tests/product/browser/test_connection_profiles_browser.py -q --no-cov
```

To repeat the large credential round trip on MySQL or MariaDB, point
`ROXYWI_MYSQL_HOST`, `ROXYWI_MYSQL_PORT`, `ROXYWI_MYSQL_DB`,
`ROXYWI_MYSQL_USER` and `ROXYWI_MYSQL_PASSWORD` at a disposable empty test
database. The application initializes the schema at test startup.

```sh
ROXYWI_DATABASE_ENGINE=mysql python -m pytest tests/integration/test_connection_profile_storage.py -q
```

## Localized feedback

Use the stable JSON `code` for profile errors and checks. For example, a
conflicting edit returns HTTP 409 with `stale_revision`. Checks return
`check_connected`, `check_unverified`, `check_accepted`, `check_rejected` or
`check_failed`. HTTPS responses also include the numeric `http_status`.
Legacy `status`, `error` and `detail` fields remain available. The UI looks up
the code in the active locale and uses a translated fallback for unknown codes.

## HTTPS consumers

A consumer stores the pair `profile_id` and `revision` and the exact reviewed
URL. Its own transaction must wrap the consumer save and `profile_https.bind`.
The worker resolves the pinned revision for the consuming group and enforces
the destination policy on every address before sending a request. Disabling
the profile stops future resolutions. The selector requires a deliberate
choice if its saved revision is no longer offered. Local settings stay available.

See [native integration settings](provider-profiles.md) for provider-specific credentials and revision selection.

## Change Center webhooks

Select an HTTPS profile in the webhook editor to pin its URL, TLS settings
and authentication. API clients supply the exact URL and a `profile` object
with `profile_id` and `revision`. Omit that field on an update to retain the
binding or send null to switch to local settings. Profile mode requires TLS
verification. The webhook signing secret remains separate.

Queued deliveries keep the selected binding. Profile edits do not change
the pinned revision. If the webhook switches profiles or detaches, deliveries
queued under its previous binding fail without contacting the new receiver.
A disabled profile also blocks delivery. Review stale deliveries and queue a
new event when appropriate. The outbox metadata is excluded from the signed
event body.

The additive migration creates a nullable `profile_binding` column. Existing
webhooks keep their local settings. Upgrade the scheduler and web processes
together before selecting profiles. Drain pending deliveries and detach
profiles before reverting to a release without profile support.
