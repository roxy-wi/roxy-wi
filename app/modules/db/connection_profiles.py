"""Persistence for connection profiles. The caller owns the transaction."""
from uuid import uuid4

from peewee import SqliteDatabase

from app.modules.db.db_model import (
    AuditDestinationRevision, ConnectionProfile, ConnectionProfileRevision, ConnectionProfileUse, Groups,
)


def database():
    return ConnectionProfile._meta.database


def _locked(query):
    return query if isinstance(database(), SqliteDatabase) else query.for_update()


def lock_group(group_id):
    return _locked(Groups.select().where(Groups.group_id == group_id)).first()


def _visible(group_id):
    return ConnectionProfile.select().where(ConnectionProfile.group_id.in_([0, int(group_id)]))


def list_visible(group_id):
    return _visible(group_id).order_by(ConnectionProfile.name)


def receiver_choices(active_group, *, all_groups=False):
    query = ConnectionProfile.select(ConnectionProfile.id, ConnectionProfile.group_id,
                                    ConnectionProfile.name, ConnectionProfile.revision,
                                    ConnectionProfile.enabled, ConnectionProfile.settings)
    if not all_groups:
        query = query.where(ConnectionProfile.group_id.in_([0, int(active_group)]))
    return list(query.order_by(ConnectionProfile.name).dicts())


def find(profile_id, group_id, *, lock=False):
    query = _visible(group_id).where(ConnectionProfile.id == profile_id)
    return (_locked(query) if lock else query).first()


def revision(profile_id, number):
    return ConnectionProfileRevision.get_or_none(profile_id=profile_id, revision=number)


def create(**values):
    return ConnectionProfile.create(**values)


def update(profile, **values):
    return ConnectionProfile.update(revision=profile.revision + 1, **values).where(
        (ConnectionProfile.id == profile.id) & (ConnectionProfile.revision == profile.revision)).execute()


def record_revision(profile, actor_id):
    ConnectionProfileRevision.create(
        profile_id=profile.id, revision=profile.revision, settings=profile.settings,
        credentials_encrypted=profile.credentials_encrypted, changed_by=actor_id,
    )


def delete(profile_id, expected_revision):
    changed = ConnectionProfile.delete().where(
        (ConnectionProfile.id == profile_id) & (ConnectionProfile.revision == expected_revision)).execute()
    if changed:
        ConnectionProfileRevision.delete().where(ConnectionProfileRevision.profile_id == profile_id).execute()
    return changed


def in_use(profile_id):
    # The caller locks the profile before checking references. Global audit
    # receivers have no group-owned use row; the pinned revision owns their FK.
    if _locked(ConnectionProfileUse.select().where(ConnectionProfileUse.profile_id == profile_id)).first() is not None:
        return True
    return _locked(AuditDestinationRevision.select(AuditDestinationRevision.id).where(
        AuditDestinationRevision.profile_id == profile_id)).first() is not None


def insert_reference(profile_id, **key):
    # Insert-only for a new immutable audit revision. Do not rebind an old use.
    return ConnectionProfileUse.create(profile_id=profile_id, **key)


def _reference(group_id, consumer, consumer_id):
    return ((ConnectionProfileUse.group_id == group_id) &
            (ConnectionProfileUse.consumer == consumer) &
            (ConnectionProfileUse.consumer_id == consumer_id))


def bind(profile_id, **key):
    # A consistent read may see a reference already released by a different
    # transaction. Keep the current-row lock from the foundation commit.
    existing = _locked(ConnectionProfileUse.select().where(_reference(**key))).first()
    if existing is None:
        return ConnectionProfileUse.create(profile_id=profile_id, assignment_id=uuid4().hex, **key)
    if existing.profile_id != profile_id or not existing.assignment_id:
        existing.profile_id = profile_id
        existing.assignment_id = uuid4().hex
        existing.save(only=[ConnectionProfileUse.profile_id, ConnectionProfileUse.assignment_id])
    return existing


def unbind(profile_id, *, assignment_id=None, **key):
    condition = (ConnectionProfileUse.profile_id == profile_id) & _reference(**key)
    if assignment_id is not None:
        condition &= ConnectionProfileUse.assignment_id == assignment_id
    return bool(ConnectionProfileUse.delete().where(condition).execute())


def binding(group_id, consumer, consumer_id, *, lock=False):
    query = ConnectionProfileUse.select().where(_reference(group_id, consumer, str(consumer_id)))
    return (_locked(query) if lock else query).first()


def bindings(group_id):
    return ConnectionProfileUse.select().where(
        (ConnectionProfileUse.group_id == group_id) & ConnectionProfileUse.pinned_revision.is_null(False))


def pin(group_id, consumer, consumer_id, revision):
    if ConnectionProfileUse.update(pinned_revision=revision, assignment_id=uuid4().hex).where(
            _reference(group_id, consumer, str(consumer_id))).execute() != 1:
        raise RuntimeError('Missing connection reference')
