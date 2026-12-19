"""Run on SQLite by default and with ROXYWI_DATABASE_ENGINE=mysql on a disposable MySQL/MariaDB DB."""
from uuid import uuid4

from app.modules.db.db_model import ConnectionProfile, ConnectionProfileRevision, Groups
from app.modules.integrations import connection_profiles as profiles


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
