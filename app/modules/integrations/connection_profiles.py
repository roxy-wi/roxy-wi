"""Group-owned, versioned outbound connections. Public views never expose secrets."""
import json
import re
from contextlib import contextmanager
from dataclasses import replace
from uuid import uuid4

from peewee import IntegrityError, SqliteDatabase

from app.modules.common.time import utc_now
from app.modules.integrations.connection_options import (
    SECRET_FIELDS, ResolvedConnection, parse_input, merge_credentials, require_credentials_for_identity_change,
)
from app.modules.db.db_model import (
    AuditDestinationRevision, ConnectionProfile, ConnectionProfileRevision, ConnectionProfileUse, Groups,
)
from app.modules.operations.queue import serialize_operation_payload, deserialize_operation_payload
from app.modules.roxywi import logger
from app.modules.roxywi.exception import (
    RoxywiConflictError, RoxywiPermissionError, RoxywiResourceNotFound, RoxywiValidationError,
)


def _visible(group_id):
    return (ConnectionProfile.group_id == int(group_id)) | (ConnectionProfile.group_id == 0)


def get(profile_id, group_id):
    profile = ConnectionProfile.get_or_none((ConnectionProfile.id == profile_id) & _visible(group_id))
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
    return [public(p) for p in ConnectionProfile.select().where(_visible(group_id)).order_by(ConnectionProfile.name)]


def receiver_choices(active_group, *, all_groups=False):
    """Expose the destination of the offered revision without authentication settings."""
    query = ConnectionProfile.select(ConnectionProfile.id, ConnectionProfile.group_id,
                                    ConnectionProfile.name, ConnectionProfile.revision,
                                    ConnectionProfile.enabled, ConnectionProfile.settings)
    if not all_groups:
        query = query.where(_visible(active_group))
    choices = []
    for profile in query.order_by(ConnectionProfile.name).dicts():
        settings = json.loads(profile.pop('settings'))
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
def _write(profile_id=None, group_id=None, scope_group_id=None):
    database = ConnectionProfile._meta.database
    with database.atomic(*(('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ())):
        scope = group_id if scope_group_id is None else scope_group_id
        if scope:
            parent = Groups.select().where(Groups.group_id == scope)
            if not isinstance(database, SqliteDatabase):
                parent = parent.for_update()
            if parent.first() is None:
                raise RoxywiValidationError('Group does not exist')
        profile = None
        if profile_id is not None:
            query = ConnectionProfile.select().where(
                (ConnectionProfile.id == profile_id) & _visible(group_id))
            if not isinstance(database, SqliteDatabase):
                query = query.for_update()
            profile = query.first()
            if profile is None:
                raise RoxywiResourceNotFound('Connection profile not found in this group')
        yield profile


def save(data, *, group_id, role, actor_id, profile_id=None):
    body = parse_input(data)
    _may_manage(body.group_id, group_id, role)
    if body.group_id and not Groups.select().where(Groups.group_id == body.group_id).exists():
        raise RoxywiValidationError('Group does not exist')
    settings = body.model_dump(exclude={'name', 'group_id', 'enabled', 'revision', 'secrets', 'clear_secrets'})
    try:
        with _write(profile_id, group_id, scope_group_id=body.group_id):
            if profile_id is not None:
                old = get(profile_id, group_id)
                _may_manage(old.group_id, group_id, role)
                if body.group_id != old.group_id:
                    raise RoxywiValidationError('Create a new profile to change its group')
                if body.revision != old.revision:
                    raise RoxywiConflictError('The profile changed; reload before saving')
                previous = deserialize_operation_payload(old.credentials_encrypted)
                require_credentials_for_identity_change(body, json.loads(old.settings), previous)
                credentials = merge_credentials(body, previous)
                encrypted = serialize_operation_payload(credentials)
                changed = ConnectionProfile.update(
                    name=body.name, enabled=body.enabled, settings=json.dumps(settings),
                    credentials_encrypted=encrypted, revision=old.revision + 1, updated_at=utc_now(),
                ).where((ConnectionProfile.id == old.id) & (ConnectionProfile.revision == old.revision)).execute()
                if changed != 1:
                    raise RoxywiConflictError('The profile changed; reload before saving')
                profile = ConnectionProfile.get_by_id(old.id)
            else:
                credentials = merge_credentials(body, {})
                profile = ConnectionProfile.create(
                    group_id=body.group_id, scope_group=body.group_id or None, name=body.name, enabled=body.enabled,
                    settings=json.dumps(settings), credentials_encrypted=serialize_operation_payload(credentials),
                    created_by=actor_id,
                )
            ConnectionProfileRevision.create(
                profile_id=profile.id, revision=profile.revision, settings=profile.settings,
                credentials_encrypted=profile.credentials_encrypted, changed_by=actor_id,
            )
    except IntegrityError:
        raise RoxywiConflictError('A connection profile with this name already exists') from None
    logger.info('Connection profile saved', user_id=actor_id, group_id=profile.group_id,
                profile_id=profile.id, revision=profile.revision)
    return public(profile)


def resolve(profile_id, group_id, *, revision=None):
    return _resolved(get(profile_id, group_id), revision)


def _resolved(profile, revision=None):
    if not profile.enabled:
        raise RoxywiConflictError('Connection profile is disabled')
    row = profile
    if revision is not None:
        row = ConnectionProfileRevision.get_or_none(
            (ConnectionProfileRevision.profile_id == profile.id) &
            (ConnectionProfileRevision.revision == revision))
        if row is None:
            raise RoxywiResourceNotFound('Connection profile revision not found')
    return ResolvedConnection(profile.id, row.revision, json.loads(row.settings),
                              deserialize_operation_payload(row.credentials_encrypted))


@contextmanager
def pin_for_receiver(profile_id, group_id):
    """Lock the current profile until the caller inserts its pinned receiver revision."""
    with _write(profile_id, group_id) as profile:
        # Use the locked row rather than another consistent read, which could
        # observe an older revision in a surrounding MySQL transaction.
        if not profile.enabled:
            raise RoxywiConflictError('Connection profile is disabled')
        yield ResolvedConnection(profile.id, profile.revision, json.loads(profile.settings),
                                 deserialize_operation_payload(profile.credentials_encrypted))


def retain_audit_receiver_pin(previous, destination):
    """Keep the existing reference during deactivation, without resolving a disabled profile."""
    if (destination.enabled or previous.destination_id != destination.id or previous.profile_id is None
            or previous.revision != destination.revision - 1):
        raise RoxywiValidationError('An existing pin can only be retained when disabling its receiver')
    # This runs inside the receiver write transaction. The normal locked lookup
    # still checks visibility, but does not open or refresh the old credentials.
    with _write(previous.profile_id, destination.group_id):
        if destination.group_id:
            ConnectionProfileUse.create(profile_id=previous.profile_id, group_id=destination.group_id,
                                        consumer='audit', consumer_id=f'{destination.id}:{destination.revision}')


def delete(profile_id, *, group_id, role, actor_id, revision):
    with _write(profile_id, group_id):
        profile = get(profile_id, group_id)
        _may_manage(profile.group_id, group_id, role)
        if (ConnectionProfileUse.select().where(ConnectionProfileUse.profile_id == profile.id).exists()
                or AuditDestinationRevision.select().where(AuditDestinationRevision.profile_id == profile.id).exists()):
            raise RoxywiConflictError('This profile is in use; disable it instead')
        changed = ConnectionProfile.delete().where(
            (ConnectionProfile.id == profile.id) & (ConnectionProfile.revision == revision)).execute()
        if changed != 1:
            raise RoxywiConflictError('The profile changed; reload before deleting')
        ConnectionProfileRevision.delete().where(ConnectionProfileRevision.profile_id == profile.id).execute()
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
    with _write(profile_id, group_id) as profile:
        if profile is None:
            raise RoxywiResourceNotFound('Connection profile not found in this group')
        connection = _resolved(profile)
        # Use the database identity, not the caller's representation of it.
        profile_id = connection.profile_id
        reference = ConnectionProfileUse.select().where(
            (ConnectionProfileUse.group_id == key['group_id']) &
            (ConnectionProfileUse.consumer == key['consumer']) &
            (ConnectionProfileUse.consumer_id == key['consumer_id']))
        if not isinstance(ConnectionProfileUse._meta.database, SqliteDatabase):
            # A consistent read may see a reference already released by a
            # different transaction. Lock the current row before choosing
            # insert or update; an immediate SQLite write is already serialized.
            reference = reference.for_update()
        existing = reference.first()
        if existing is None:
            existing = ConnectionProfileUse.create(profile_id=profile_id, assignment_id=uuid4().hex, **key)
        elif existing.profile_id != profile_id or not existing.assignment_id:
            existing.profile_id = profile_id
            existing.assignment_id = uuid4().hex
            existing.save(only=[ConnectionProfileUse.profile_id, ConnectionProfileUse.assignment_id])
        return replace(connection, assignment_id=existing.assignment_id)


def unbind_use(profile_id, group_id, *, consumer, consumer_id, assignment_id=None):
    """Retryable releases must supply the identity returned by bind_use.

    Omitting the identity is reserved for immediate owner cleanup in its
    enclosing write transaction; do not queue or retry such a release.
    """
    key = _consumer_key(group_id, consumer, consumer_id)
    condition = ((ConnectionProfileUse.profile_id == profile_id) &
                 (ConnectionProfileUse.group_id == key['group_id']) &
                 (ConnectionProfileUse.consumer == key['consumer']) &
                 (ConnectionProfileUse.consumer_id == key['consumer_id']))
    if assignment_id is not None:
        if not isinstance(assignment_id, str) or not re.fullmatch(r'[0-9a-f]{32}', assignment_id):
            raise RoxywiValidationError('Invalid connection profile assignment identity')
        condition &= ConnectionProfileUse.assignment_id == assignment_id
    return bool(ConnectionProfileUse.delete().where(condition).execute())
