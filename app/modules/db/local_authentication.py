"""Persistence queries for local authentication; callers own the transactions."""
from peewee import SqliteDatabase

from app.modules.db.db_model import (
    AuthenticationChallenge, AuthenticationEvent, AuthenticationPolicy,
    RecoveryCode, TotpCredential, User, UserGroups, UserSecurity,
)


def transaction(*, write):
    database = UserSecurity._meta.database
    return database.atomic('IMMEDIATE') if write and isinstance(database, SqliteDatabase) else database.atomic()


def user_by_id(user_id):
    return User.get_or_none(User.user_id == user_id)


def user_by_name(username):
    return User.get(User.username == username)


def all_users(*, ordered=False):
    return User.select().order_by(User.user_id) if ordered else User.select()

def current_user(user_id):
    query = User.select().where(User.user_id == user_id)
    database = User._meta.database
    if database.in_transaction() and not isinstance(database, SqliteDatabase):
        query = query.for_update()
    return query.first()

def state(user_id, credential_version=None, *, lock=False):
    query = UserSecurity.select().where(UserSecurity.user_id == user_id)
    if lock and not isinstance(UserSecurity._meta.database, SqliteDatabase):
        query = query.for_update()
    row = query.first()
    if row is None and lock:
        row, _ = UserSecurity.get_or_create(user_id=user_id,
                                          defaults={'password_version': credential_version})
    return row

def epoch_row(user_id):
    return (UserSecurity.select(UserSecurity.epoch).join(User, on=(UserSecurity.user_id == User.user_id))
           .join(AuthenticationPolicy, on=(AuthenticationPolicy.id == 1))
           .where(User.user_id == user_id).first())

def initialize_legacy_account(user_id, version):
    UserSecurity.get_or_create(user_id=user_id, defaults={'password_version': version, 'legacy_allowed': True})


def policy(*, create=False, locking=False):
    if create:
        row, _ = AuthenticationPolicy.get_or_create(id=1)
        if not locking:
            return row
    query = AuthenticationPolicy.select().where(AuthenticationPolicy.id == 1)
    if locking and not isinstance(AuthenticationPolicy._meta.database, SqliteDatabase):
        query = query.for_update()
    return query.first()


def update_policy(policy_id, **values):
    AuthenticationPolicy.update(**values).where(AuthenticationPolicy.id == policy_id).execute()


def bump_all_epochs():
    UserSecurity.update(epoch=UserSecurity.epoch + 1).execute()

def _memberships(user_id, *, locking=True):
    query = UserGroups.select().where(UserGroups.user_id == user_id)
    database = UserGroups._meta.database
    if locking and database.in_transaction() and not isinstance(database, SqliteDatabase):
        query = query.for_update()
    return query

def has_admin_membership(user_id, *, locking=True):
    return _memberships(user_id, locking=locking).where(UserGroups.user_role_id <= 2).exists()


def manages_group(user_id, group_id):
    return _memberships(user_id).where((UserGroups.user_group_id == group_id) &
                                       (UserGroups.user_role_id == 1)).exists()

def append_event(user_id, event, outcome, timestamp, max_events):
    AuthenticationEvent.delete().where(AuthenticationEvent.created_at < timestamp - 90 * 86400).execute()
    AuthenticationEvent.create(user_id=user_id, event=event, outcome=outcome, created_at=timestamp)
    cutoff = AuthenticationEvent.select(AuthenticationEvent.id).order_by(AuthenticationEvent.id.desc()).offset(max_events - 1).scalar()
    if cutoff is not None:
        AuthenticationEvent.delete().where(AuthenticationEvent.id < cutoff).execute()

def challenge(token_hash):
    return AuthenticationChallenge.get_or_none(AuthenticationChallenge.token_hash == token_hash)


def prune_challenges(user_id, timestamp):
    AuthenticationChallenge.delete().where((AuthenticationChallenge.user_id == user_id) &
        ((AuthenticationChallenge.expires_at < timestamp) | (AuthenticationChallenge.used == True))).execute()


def live_challenges(user_id, timestamp):
    return AuthenticationChallenge.select().where(
        (AuthenticationChallenge.user_id == user_id) & (AuthenticationChallenge.used == False) &
        (AuthenticationChallenge.expires_at >= timestamp)).count()


def create_challenge(**values):
    return AuthenticationChallenge.create(**values)


def charge_challenge(token_hash, purpose, binding, timestamp):
    eligible = ((AuthenticationChallenge.token_hash == token_hash) &
                (AuthenticationChallenge.purpose == purpose) & (AuthenticationChallenge.binding == binding) &
                (AuthenticationChallenge.expires_at >= timestamp) &
                (AuthenticationChallenge.used == False) & (AuthenticationChallenge.attempts < 5))
    if AuthenticationChallenge.update(attempts=AuthenticationChallenge.attempts + 1).where(eligible).execute():
        return AuthenticationChallenge.get_by_id(token_hash)
    return None


def lock_live_challenge(token_hash, purpose, binding, timestamp):
    query = AuthenticationChallenge.select().where(
        AuthenticationChallenge.token_hash == token_hash,
        AuthenticationChallenge.purpose == purpose, AuthenticationChallenge.binding == binding,
        AuthenticationChallenge.expires_at >= timestamp, AuthenticationChallenge.used == False,
        AuthenticationChallenge.attempts < 5)
    if not isinstance(AuthenticationChallenge._meta.database, SqliteDatabase):
        query = query.for_update()
    return query.get_or_none()


def rotate_challenge(token_hash, replacement_hash):
    return AuthenticationChallenge.update(token_hash=replacement_hash).where(
        AuthenticationChallenge.token_hash == token_hash).execute()


def has_recovery(user_id):
    return RecoveryCode.select().where(RecoveryCode.user_id == user_id).exists()


def consume_challenge(token_hash):
    AuthenticationChallenge.update(used=True).where(AuthenticationChallenge.token_hash == token_hash).execute()


def delete_challenges(user_id):
    AuthenticationChallenge.delete().where(AuthenticationChallenge.user_id == user_id).execute()


def change_challenge_payload(token_hash, payload):
    AuthenticationChallenge.update(payload=payload).where(AuthenticationChallenge.token_hash == token_hash).execute()


def all_challenges():
    return AuthenticationChallenge.select()


def lock_state_row(user_id):
    UserSecurity.update(failed_attempts=UserSecurity.failed_attempts).where(UserSecurity.user_id == user_id).execute()


def set_failures(user_id, attempts, blocked_until):
    UserSecurity.update(failed_attempts=attempts, blocked_until=blocked_until).where(UserSecurity.user_id == user_id).execute()


def invalidate_sessions(user_id, version):
    UserSecurity.update(epoch=UserSecurity.epoch + 1, password_version=version,
                        failed_attempts=0, blocked_until=0).where(UserSecurity.user_id == user_id).execute()

def consume_recovery(user_id, code_digest, timestamp):
    return bool(RecoveryCode.update(used_at=timestamp).where(
        (RecoveryCode.user_id == user_id) & (RecoveryCode.digest == code_digest) &
        RecoveryCode.used_at.is_null()).execute())


def delete_recovery(user_id):
    RecoveryCode.delete().where(RecoveryCode.user_id == user_id).execute()


def replace_recovery(user_id, digests):
    delete_recovery(user_id)
    RecoveryCode.insert_many([dict(user_id=user_id, digest=value) for value in digests]).execute()


def count_recovery(user_id):
    return RecoveryCode.select().where((RecoveryCode.user_id == user_id) & RecoveryCode.used_at.is_null()).count()


def totp_row(user_id, *, locking=False):
    query = TotpCredential.select().where(TotpCredential.user_id == user_id)
    database = TotpCredential._meta.database
    if locking and database.in_transaction() and not isinstance(database, SqliteDatabase):
        query = query.for_update()
    return query.first()


def advance_totp(user_id, counter):
    return bool(TotpCredential.update(last_counter=counter).where(
        (TotpCredential.user_id == user_id) & (TotpCredential.last_counter < counter)).execute())


def change_totp(user_id, **values):
    TotpCredential.update(**values).where(TotpCredential.user_id == user_id).execute()


def create_totp(user_id, **values):
    TotpCredential.create(user_id=user_id, **values)


def delete_totp(user_id):
    TotpCredential.delete().where(TotpCredential.user_id == user_id).execute()


def all_totp():
    return TotpCredential.select()
