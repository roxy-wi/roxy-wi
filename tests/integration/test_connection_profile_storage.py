"""Run on SQLite by default and with ROXYWI_DATABASE_ENGINE=mysql on a disposable MySQL/MariaDB DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from peewee import SqliteDatabase

from app.modules.db.db_model import (
    ConnectionProfile,
    ConnectionProfileRevision,
    ConnectionProfileUse,
    Groups,
)
from app.modules.integrations import connection_profiles as profiles
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiResourceNotFound


def test_large_encrypted_credentials_survive_update_and_pinned_read():
    database = ConnectionProfile._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'profile-test-{uuid4().hex}').group_id
        actor = dict(group_id=group, role=1, actor_id=1)
        data = dict(name='Large token', group_id=group, transport='https', auth='bearer',
                    url='https://example.test/events')
        token = 'a' * 50000
        created = profiles.save(dict(data, secrets={'token': token}), **actor)
        profile_id = created['id']
        current = ConnectionProfile.get_by_id(profile_id)
        assert len(current.credentials_encrypted.encode()) > 65535
        assert profiles.resolve(profile_id, group).credentials['token'] == token

        profiles.save(dict(data, revision=1, secrets={'token': 'replacement'}), profile_id=profile_id, **actor)
        history = ConnectionProfileRevision.get(profile_id=profile_id, revision=1)
        assert len(history.credentials_encrypted.encode()) > 65535
        assert profiles.resolve(profile_id, group).credentials['token'] == 'replacement'
        assert profiles.resolve(profile_id, group, revision=1).credentials['token'] == token
        transaction.rollback()


def test_same_profile_integer_and_decimal_string_preserve_assignment():
    database = ConnectionProfile._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'profile-test-{uuid4().hex}').group_id
        actor = {'group_id': group, 'role': 1, 'actor_id': 1}
        profile_id = profiles.save({'name': 'Stable ID', 'group_id': group, 'transport': 'https',
                                    'url': 'https://example.test/events', 'auth': 'none'}, **actor)['id']
        key = {'consumer': 'feed', 'consumer_id': 'same-profile'}
        with pytest.raises(RoxywiResourceNotFound):
            profiles.bind_use(None, group, **key)
        original = profiles.bind_use(profile_id, group, **key)
        repeated = profiles.bind_use(str(profile_id), group, **key)
        row = ConnectionProfileUse.get(group_id=group, **key)

        assert repeated.profile_id == row.profile_id == profile_id
        assert repeated.assignment_id == row.assignment_id == original.assignment_id
        assert profiles.unbind_use(profile_id, group, assignment_id=original.assignment_id, **key)
        assert not ConnectionProfileUse.select().where(ConnectionProfileUse.group_id == group).exists()
        transaction.rollback()


def test_delete_without_profile_id_raises_not_found():
    database = ConnectionProfile._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'profile-test-{uuid4().hex}').group_id
        actor = {'group_id': group, 'role': 1, 'actor_id': 1}
        profile_id = profiles.save({'name': 'Keep existing profile', 'group_id': group, 'transport': 'https',
                                    'url': 'https://example.test/events', 'auth': 'none'}, **actor)['id']
        with pytest.raises(RoxywiResourceNotFound):
            profiles.delete(None, revision=1, **actor)
        assert profiles.resolve(profile_id, group).profile_id == profile_id
        transaction.rollback()


@pytest.mark.parametrize('snapshot_isolation', [False, True])
def test_rebind_after_concurrent_release_uses_current_reference(snapshot_isolation):
    """A MySQL repeatable-read owner may still see a committed release in its snapshot."""
    database = ConnectionProfile._meta.database
    if isinstance(database, SqliteDatabase):
        pytest.skip('Requires MySQL/MariaDB repeatable-read snapshots')
    supports_snapshot_isolation = bool(
        database.execute_sql("SHOW SESSION VARIABLES LIKE 'innodb_snapshot_isolation'").fetchone())
    if snapshot_isolation and not supports_snapshot_isolation:
        pytest.skip('Engine does not expose MariaDB snapshot-isolation setting')
    group = Groups.create(name=f'profile-test-{uuid4().hex}').group_id
    actor = {'group_id': group, 'role': 1, 'actor_id': 1}
    data = {'group_id': group, 'transport': 'https', 'url': 'https://example.test/events', 'auth': 'none'}
    key = {'consumer': 'feed', 'consumer_id': 'concurrent-release'}
    created = []
    observed = Event()
    released = Event()
    try:
        for name in ('Original', 'Replacement'):
            created.append(profiles.save(dict(data, name=name), **actor)['id'])
        first, second = created
        original = profiles.bind_use(first, group, **key)
        releasing_connection = database.execute_sql('SELECT CONNECTION_ID()').fetchone()[0]

        def rebind():
            with database.connection_context():
                database.execute_sql('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                # Cover MariaDB 11.4/MySQL current-read semantics and the
                # stronger snapshot-isolation mode on newer MariaDB engines.
                if supports_snapshot_isolation:
                    mode = 'ON' if snapshot_isolation else 'OFF'
                    database.execute_sql(f'SET SESSION innodb_snapshot_isolation={mode}')
                database.execute_sql('SET SESSION innodb_lock_wait_timeout = 5')
                owner_connection = database.execute_sql('SELECT CONNECTION_ID()').fetchone()[0]
                assert owner_connection != releasing_connection
                with database.atomic():
                    assert ConnectionProfileUse.get(group_id=group, **key).assignment_id == original.assignment_id
                    observed.set()
                    assert released.wait(10), 'Release transaction did not complete'
                    # Verify that this is a real stale consistent-read snapshot.
                    assert ConnectionProfileUse.get(group_id=group, **key).profile_id == first
                    return profiles.bind_use(second, group, **key)

        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(rebind)
            try:
                assert observed.wait(10), 'Owner transaction did not establish its snapshot'
                assert profiles.unbind_use(first, group, assignment_id=original.assignment_id, **key)
            finally:
                released.set()
            replacement = owner.result(timeout=15)

        row = ConnectionProfileUse.get_or_none(group_id=group, **key)
        assert row is not None, 'bind_use returned an assignment but no reference was committed'
        assert row.profile_id == replacement.profile_id == second
        assert row.assignment_id == replacement.assignment_id != original.assignment_id
        with pytest.raises(RoxywiConflictError, match='in use'):
            profiles.delete(second, revision=1, **actor)
        assert profiles.unbind_use(second, group, assignment_id=replacement.assignment_id, **key)
    finally:
        ConnectionProfileUse.delete().where(ConnectionProfileUse.group_id == group).execute()
        for profile in created:
            profiles.delete(profile, revision=1, **actor)
        Groups.delete().where(Groups.group_id == group).execute()


def test_reference_changes_rollback_with_owner():
    database = ConnectionProfile._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'consumer-test-{uuid4().hex}').group_id
        profile = profiles.save(dict(name=f'Shared-{uuid4().hex}', group_id=0, host='example.test'),
                                group_id=group, role=1, actor_id=1)
        key = dict(consumer='feed', consumer_id='42')
        with database.atomic() as inner:
            profiles.bind_use(profile['id'], group, **key)
            inner.rollback()
        assert not profiles.unbind_use(profile['id'], group, **key)
        profiles.bind_use(profile['id'], group, **key)
        assert profiles.unbind_use(profile['id'], group, **key)
        transaction.rollback()
