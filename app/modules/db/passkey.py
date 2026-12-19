"""Persistence helpers for local passkeys (caller owns the transaction)."""
from peewee import SqliteDatabase

from app.modules.db.db_model import PasskeyCredential, PasskeyIdentity, User


def credentials(user_id, rp_id=None, *, locking=False):
    query = PasskeyCredential.select().where(PasskeyCredential.user_id == user_id)
    if rp_id is not None:
        query = query.where(PasskeyCredential.rp_id == rp_id)
    if locking and not isinstance(PasskeyCredential._meta.database, SqliteDatabase):
        query = query.for_update()
    return query


def has_credential(user_id, *, locking=True):
    database = PasskeyCredential._meta.database
    return credentials(user_id, locking=locking and database.in_transaction()).limit(1).get_or_none() is not None


def identity(user_id, user_handle):
    row, _ = PasskeyIdentity.get_or_create(user_id=user_id, defaults={'user_handle': user_handle})
    return row


def user_by_login(login):
    return User.get_or_none(User.username == login)


def exists(credential_hash):
    return PasskeyCredential.select().where(PasskeyCredential.credential_hash == credential_hash).exists()


def create(**values):
    return PasskeyCredential.create(**values)


def lock_credential(user_id, rp_id, credential_hash):
    return credentials(user_id, rp_id, locking=True).where(
        PasskeyCredential.credential_hash == credential_hash).get_or_none()


def record_use(row, **values):
    return PasskeyCredential.update(use_revision=row.use_revision + 1, **values).where(
        PasskeyCredential.credential_hash == row.credential_hash,
        PasskeyCredential.sign_count == row.sign_count,
        PasskeyCredential.use_revision == row.use_revision).execute() == 1


def delete(row):
    return row.delete_instance()


def remove_all(user_id):
    PasskeyCredential.delete().where(PasskeyCredential.user_id == user_id).execute()
    PasskeyIdentity.delete().where(PasskeyIdentity.user_id == user_id).execute()
