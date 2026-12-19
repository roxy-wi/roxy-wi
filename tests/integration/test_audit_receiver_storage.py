"""Run on SQLite by default, or on an isolated MySQL/MariaDB DB using ROXYWI_DATABASE_ENGINE=mysql."""
from uuid import uuid4

import pytest

from app.modules.audit import destinations
from app.modules.db.db_model import AuditDestination, AuditDestinationRevision, Groups
from app.modules.integrations import connection_profiles
from app.modules.roxywi.exception import RoxywiConflictError


def test_large_receiver_credentials_survive_update_and_pinned_read():
    database = AuditDestination._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'audit-test-{uuid4().hex}').group_id
        actor = dict(group_id=group, role=1, actor_id=1)
        token = 'a' * 50_000
        base = dict(name=f'audit-receiver-{uuid4().hex}', group_id=group, enabled=False)
        connection = dict(transport='https', url='https://example.test/events', auth='bearer')
        created = destinations.save({**base, 'connection': {**connection, 'secrets': {'token': 'original'}}}, **actor)
        updated = destinations.save({**base, 'revision': 1,
                                     'connection': {**connection, 'secrets': {'token': token}}},
                                    destination_id=created['id'], **actor)
        assert updated['revision'] == 2
        destinations.save({**base, 'revision': 2,
                           'connection': {**connection, 'secrets': {'token': 'replacement'}}},
                          destination_id=created['id'], **actor)
        current = AuditDestination.get_by_id(created['id'])
        assert current.revision == 3
        assert destinations.resolve_revision(destinations.revision(current)).credentials['token'] == 'replacement'
        pinned = AuditDestinationRevision.get(
            (AuditDestinationRevision.destination_id == current.id) & (AuditDestinationRevision.revision == 2)
        )
        assert len(pinned.credentials_encrypted.encode()) > 65_535
        assert destinations.resolve_revision(pinned).credentials['token'] == token
        transaction.rollback()


def test_global_receiver_pins_and_releases_a_shared_profile_on_each_database():
    database = AuditDestination._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'audit-admin-{uuid4().hex}').group_id
        actor = dict(group_id=group, role=1, actor_id=1)
        profile = connection_profiles.save(dict(name=f'audit-profile-{uuid4().hex}', group_id=0,
            transport='https', url='https://example.test/events', auth='none'), **actor)
        receiver = destinations.save(dict(name=f'global-receiver-{uuid4().hex}', group_id=0,
            enabled=False, profile_id=profile['id'], profile_revision=profile['revision']), **actor)
        pinned = destinations.revision(AuditDestination.get_by_id(receiver['id']))
        assert destinations.resolve_revision(pinned).settings['url'] == 'https://example.test/events'
        with pytest.raises(RoxywiConflictError, match='in use'):
            connection_profiles.delete(profile['id'], revision=1, **actor)
        destinations.delete(receiver['id'], expected_revision=1, **actor)
        connection_profiles.delete(profile['id'], revision=1, **actor)
        transaction.rollback()


@pytest.mark.parametrize('global_receiver', [False, True])
def test_profile_refactor_preserves_pinned_audit_work_and_restricts_profile_delete(global_receiver):
    from app.modules.audit import events
    from app.modules.db.db_model import AuditDelivery, ConnectionProfileUse

    database = AuditDestination._meta.database
    with database.atomic() as transaction:
        group = Groups.create(name=f'audit-pins-{uuid4().hex}').group_id
        actor = dict(group_id=group, role=1, actor_id=1)
        scope = 0 if global_receiver else group
        data = dict(name=f'profile-{uuid4().hex}', group_id=scope, transport='https', auth='none',
                    url='https://original.example.test/events')
        profile = connection_profiles.save(data, **actor)
        config = dict(name=f'receiver-{uuid4().hex}', group_id=scope, enabled=True,
                      profile_id=profile['id'], profile_revision=1, events=['test.pinned'])
        receiver = destinations.save(config, **actor)
        pinned = destinations.revision(AuditDestination.get_by_id(receiver['id']))
        event_id = events.record('test.pinned', 'succeeded', user_id=1, group_id=group)
        queued = AuditDelivery.get(AuditDelivery.event_id == event_id)
        assert queued.destination_revision_id == pinned.id
        assert destinations.resolve_revision(pinned).settings['url'] == data['url']

        updated = connection_profiles.save({**data, 'revision': 1, 'enabled': False,
                                            'url': 'https://updated.example.test/events'},
                                           profile_id=profile['id'], **actor)
        destinations.save({**config, 'revision': 1, 'enabled': False}, destination_id=receiver['id'], **actor)
        disabled = destinations.revision(AuditDestination.get_by_id(receiver['id']))
        assert (disabled.profile_id, disabled.profile_revision) == (profile['id'], 1)
        assert disabled.settings == pinned.settings
        assert disabled.credentials_encrypted == pinned.credentials_encrypted
        assert AuditDelivery.get_by_id(queued.id).destination_revision_id == pinned.id
        uses = ConnectionProfileUse.select().where(ConnectionProfileUse.profile_id == profile['id'])
        assert uses.count() == (0 if global_receiver else 2)
        with pytest.raises(RoxywiConflictError, match='in use'):
            connection_profiles.delete(profile['id'], revision=updated['revision'], **actor)
        transaction.rollback()
