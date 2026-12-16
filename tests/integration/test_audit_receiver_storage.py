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
