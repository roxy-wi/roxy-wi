"""Persistence for personal API credentials. Callers own transactions and policy."""
from peewee import SqliteDatabase

from app.modules.db.db_model import (
    ConfigChange, ConfigChangeTarget, PersonalAccessToken, PersonalTokenGate,
    Server, Services, User, UserGroups,
)


def transaction():
    database = PersonalAccessToken._meta.database
    return database.atomic(*(('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ()))


def _for_update(query, model):
    return query if isinstance(model._meta.database, SqliteDatabase) else query.for_update()


def owner(user_id, *, lock=False):
    query = User.select().where(User.user_id == user_id)
    return (_for_update(query, User) if lock else query).first()


def gate_for_locked_owner(user_id):
    """The service must lock the user row before obtaining the gate."""
    PersonalTokenGate.get_or_create(user_id=user_id)
    return _for_update(PersonalTokenGate.select().where(PersonalTokenGate.user_id == user_id),
                       PersonalTokenGate).get()


def update_gate(gate, **fields):
    PersonalTokenGate.update(**fields).where(PersonalTokenGate.user_id == gate.user_id).execute()


def membership(user_id, group_id, *, lock=False):
    query = UserGroups.select().where(
        (UserGroups.user_id == user_id) & (UserGroups.user_group_id == group_id))
    return (_for_update(query, UserGroups) if lock else query).first()


def member_groups(user_id):
    return {group_id for (group_id,) in UserGroups.select(UserGroups.user_group_id)
            .where(UserGroups.user_id == user_id).tuples()}


def _owned(user_id):
    return PersonalAccessToken.select().where(PersonalAccessToken.user_id == user_id)


def list_owned(user_id):
    return _owned(user_id).order_by(PersonalAccessToken.created_at.desc())


def count_owned(user_id):
    return _owned(user_id).count()


def count_active(user_id, now):
    return _owned(user_id).where(
        PersonalAccessToken.revoked_at.is_null(True) & (PersonalAccessToken.expires_at > now)).count()


def insert(**fields):
    return PersonalAccessToken.create(**fields)


def by_id(token_id):
    return PersonalAccessToken.get_or_none(PersonalAccessToken.id == token_id)


def owned_token(token_id, user_id):
    return _owned(user_id).where(PersonalAccessToken.id == token_id).first()


def revoke(token_id, user_id, now):
    return PersonalAccessToken.update(revoked_at=now).where(
        (PersonalAccessToken.id == token_id) & (PersonalAccessToken.user_id == user_id) &
        PersonalAccessToken.revoked_at.is_null(True)).execute()


def revoke_all(user_id, now):
    return PersonalAccessToken.update(revoked_at=now).where(
        (PersonalAccessToken.user_id == user_id) & PersonalAccessToken.revoked_at.is_null(True)).execute()


def purge_metadata(cutoff):
    eligible = (PersonalAccessToken.expires_at < cutoff) | (
        PersonalAccessToken.revoked_at.is_null(False) & (PersonalAccessToken.revoked_at < cutoff))
    ids = [row.id for row in PersonalAccessToken.select(PersonalAccessToken.id).where(eligible).limit(1000)]
    return PersonalAccessToken.delete().where(PersonalAccessToken.id.in_(ids)).execute() if ids else 0


def touch(token_id, now, cutoff):
    PersonalAccessToken.update(last_used_at=now).where(
        (PersonalAccessToken.id == token_id) &
        (PersonalAccessToken.last_used_at.is_null(True) |
         (PersonalAccessToken.last_used_at < cutoff))).execute()


def managed_server(value):
    field = Server.server_id if isinstance(value, int) or str(value).isdigit() else Server.ip
    return Server.get_or_none(field == value)


def change_by_id(change_id):
    return ConfigChange.get_or_none(ConfigChange.id == change_id)


def change_targets(change_id):
    return ConfigChangeTarget.select().where(ConfigChangeTarget.change == change_id)


def service_by_slug(slug):
    return Services.get_or_none(Services.slug == slug)


def server_replicas(primary_id):
    return Server.select().where(Server.master == primary_id)
