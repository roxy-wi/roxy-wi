"""Group-owned, versioned outbound connections. Public views never expose secrets."""
import json
import re
from contextlib import contextmanager
from dataclasses import replace

from peewee import IntegrityError, SqliteDatabase

from app.modules.common.time import utc_now
from app.modules.integrations.connection_errors import ProfileConflictError, ProfileValidationError
from app.modules.integrations.connection_options import (
    SECRET_FIELDS, ResolvedConnection, parse_input, merge_credentials, require_credentials_for_identity_change,
)
from app.modules.db import connection_profiles as store
from app.modules.operations.queue import serialize_operation_payload, deserialize_operation_payload
from app.modules.roxywi import logger
from app.modules.roxywi.exception import (
    RoxywiPermissionError, RoxywiResourceNotFound, RoxywiValidationError,
)


def get(profile_id, group_id, *, lock=False):
    profile = store.find(profile_id, group_id, lock=lock)
    if profile is None:
        raise RoxywiResourceNotFound('Connection profile not found in this group')
    return profile


def public(profile):
    credentials = deserialize_operation_payload(profile.credentials_encrypted)
    return dict(id=profile.id, group_id=profile.group_id, name=profile.name,
                enabled=bool(profile.enabled), revision=profile.revision,
                settings=json.loads(profile.settings),
                configured={key: bool(credentials.get(key)) for key in sorted(SECRET_FIELDS)})


def list_profiles(group_id):
    return [public(p) for p in store.list_visible(group_id)]


def receiver_choices(active_group, *, all_groups=False):
    """Expose the destination of the offered revision without authentication settings."""
    choices = []
    for profile in store.receiver_choices(active_group, all_groups=all_groups):
        settings = json.loads(profile.pop('settings'))
        if settings.get('purpose'):
            continue
        keys = ('transport', 'url') if settings['transport'] == 'https' else ('transport', 'host', 'port')
        profile['endpoint'] = {key: settings[key] for key in keys}
        choices.append(profile)
    return choices


def _may_manage(profile_group, active_group, role):
    if int(role) == 1:
        return
    if int(role) != 2 or int(profile_group) == 0 or int(profile_group) != int(active_group):
        raise RoxywiPermissionError('Cannot manage this connection profile')


@contextmanager
def write_transaction(profile_id=None, group_id=None, scope_group_id=None):
    database = store.database()
    with database.atomic(*(('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ())):
        scope = group_id if scope_group_id is None else scope_group_id
        if scope and store.lock_group(scope) is None:
            raise ProfileValidationError('missing_group', 'Group does not exist')
        yield get(profile_id, group_id, lock=True) if profile_id is not None else None


def save(data, *, group_id, role, actor_id, profile_id=None):
    body = parse_input(data)
    _may_manage(body.group_id, group_id, role)
    settings = body.model_dump(exclude={'name', 'group_id', 'enabled', 'revision', 'secrets', 'clear_secrets'})
    try:
        with write_transaction(profile_id, group_id, scope_group_id=body.group_id) as old:
            if profile_id is not None:
                _may_manage(old.group_id, group_id, role)
                if body.purpose != json.loads(old.settings).get('purpose', ''):
                    raise ProfileValidationError('invalid_profile', 'Create a new profile for another integration')
                if body.group_id != old.group_id:
                    raise ProfileValidationError('immutable_group', 'Create a new profile to change its group')
                if body.revision != old.revision:
                    raise ProfileConflictError('stale_revision', 'The profile changed; reload before saving')
                previous = deserialize_operation_payload(old.credentials_encrypted)
                require_credentials_for_identity_change(body, json.loads(old.settings), previous)
                credentials = merge_credentials(body, previous)
                encrypted = serialize_operation_payload(credentials)
                changed = store.update(old,
                    name=body.name, enabled=body.enabled, settings=json.dumps(settings),
                    credentials_encrypted=encrypted, updated_at=utc_now(),
                )
                if changed != 1:
                    raise ProfileConflictError('stale_revision', 'The profile changed; reload before saving')
                profile = get(old.id, group_id, lock=True)
            else:
                credentials = merge_credentials(body, {})
                profile = store.create(
                    group_id=body.group_id, scope_group=body.group_id or None, name=body.name, enabled=body.enabled,
                    settings=json.dumps(settings), credentials_encrypted=serialize_operation_payload(credentials),
                    created_by=actor_id,
                )
            store.record_revision(profile, actor_id)
    except IntegrityError:
        raise ProfileConflictError('duplicate_name', 'A connection profile with this name already exists') from None
    logger.info('Connection profile saved', user_id=actor_id, group_id=profile.group_id,
                profile_id=profile.id, revision=profile.revision)
    return public(profile)


def resolve(profile_id, group_id, *, revision=None):
    return _resolved(get(profile_id, group_id), revision)


def _resolved(profile, revision=None):
    if not profile.enabled:
        raise ProfileConflictError('disabled', 'Connection profile is disabled')
    row = profile
    if revision is not None:
        row = store.revision(profile.id, revision)
        if row is None:
            raise RoxywiResourceNotFound('Connection profile revision not found')
    return ResolvedConnection(profile.id, row.revision, json.loads(row.settings),
                              deserialize_operation_payload(row.credentials_encrypted))


@contextmanager
def pin_for_receiver(profile_id, group_id):
    """Lock the current profile until the caller inserts its pinned receiver revision."""
    with write_transaction(profile_id, group_id) as profile:
        # Use the locked row rather than another consistent read, which could
        # observe an older revision in a surrounding MySQL transaction.
        yield _resolved(profile)


def retain_audit_receiver_pin(previous, destination):
    """Keep the existing reference during deactivation, without resolving a disabled profile."""
    if (destination.enabled or previous.destination_id != destination.id or previous.profile_id is None
            or previous.revision != destination.revision - 1):
        raise RoxywiValidationError('An existing pin can only be retained when disabling its receiver')
    # This runs inside the receiver write transaction. The normal locked lookup
    # still checks visibility, but does not open or refresh the old credentials.
    with write_transaction(previous.profile_id, destination.group_id):
        if destination.group_id:
            store.insert_reference(previous.profile_id, group_id=destination.group_id,
                                   consumer='audit', consumer_id=f'{destination.id}:{destination.revision}')


def delete(profile_id, *, group_id, role, actor_id, revision):
    with write_transaction(profile_id, group_id) as profile:
        if profile is None:
            raise RoxywiResourceNotFound('Connection profile not found in this group')
        _may_manage(profile.group_id, group_id, role)
        if store.in_use(profile.id):
            raise ProfileConflictError('in_use', 'This profile is in use; disable it instead')
        changed = store.delete(profile.id, revision)
        if changed != 1:
            raise ProfileConflictError('stale_revision', 'The profile changed; reload before deleting')
    logger.info('Connection profile deleted', user_id=actor_id, group_id=profile.group_id, profile_id=profile.id)


def _consumer_key(group_id, consumer, consumer_id):
    if (type(group_id) is not int or group_id < 1 or not isinstance(consumer, str)
            or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', consumer)
            or type(consumer_id) not in (str, int) or not 1 <= len(str(consumer_id)) <= 128):
        raise RoxywiValidationError('Invalid connection profile reference')
    return dict(group_id=group_id, consumer=consumer, consumer_id=str(consumer_id))


def bind_use(profile_id, group_id, *, consumer, consumer_id):
    """Consumers register their reference in the transaction creating that use."""
    key = _consumer_key(group_id, consumer, consumer_id)
    with write_transaction(profile_id, group_id) as profile:
        if profile is None:
            raise RoxywiResourceNotFound('Connection profile not found in this group')
        connection = _resolved(profile)
        # Bind the canonical database identity, not the caller's representation.
        assignment = store.bind(connection.profile_id, **key)
        return replace(connection, assignment_id=assignment.assignment_id)


def unbind_use(profile_id, group_id, *, consumer, consumer_id, assignment_id=None):
    """Retryable releases must supply the identity returned by bind_use.

    Omitting the identity is reserved for immediate owner cleanup in its
    enclosing write transaction; do not queue or retry such a release.
    """
    key = _consumer_key(group_id, consumer, consumer_id)
    if assignment_id is not None and (not isinstance(assignment_id, str)
                                      or not re.fullmatch(r'[0-9a-f]{32}', assignment_id)):
        raise RoxywiValidationError('Invalid connection profile assignment identity')
    return store.unbind(profile_id, assignment_id=assignment_id, **key)
