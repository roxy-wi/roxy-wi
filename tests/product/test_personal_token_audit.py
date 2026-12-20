"""Normal HTTP credential lifecycle with real audit hooks and synthetic faults."""
from datetime import timedelta
import hashlib
import json
from uuid import uuid4

import pytest

from app.modules.api_tokens import service
from app.modules.audit import destinations, events
from app.modules.common.time import utc_now
from app.modules.db import db_model as m
from app.modules.roxywi import auth
from tests.product.test_personal_tokens import URL, body


@pytest.fixture
def audit_on(product):
    destinations.save({
        'name': 'PAT integration test', 'group_id': 1, 'enabled': True, 'events': ['*'],
        'connection': {'transport': 'https', 'url': 'https://audit.example.test/events'},
    }, actor_id=product.admin.user_id, group_id=1, role=1)
    assert events.enabled()


def audit_rows(event_type, outcome=None):
    rows = m.AuditEvent.select().where(m.AuditEvent.event_type == event_type)
    return rows if outcome is None else rows.where(m.AuditEvent.outcome == outcome)


@pytest.mark.parametrize('occupancy', [99, 100])
def test_revocation_uses_reserve_and_retry_is_idempotent(product_client, product, audit_on, monkeypatch, occupancy):
    issued = product_client.post(URL, json=body())
    assert issued.status_code == 201
    token_id = issued.json['token']['id']
    monkeypatch.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
    m.AuditState.update(records=occupancy).execute()

    result = product_client.delete(f'{URL}/{token_id}')
    assert result.status_code == 200 and result.json == {'status': 'revoked'}
    first_revocation = m.PersonalAccessToken.get_by_id(token_id).revoked_at
    assert first_revocation is not None
    assert m.AuditState.get_by_id(1).records == occupancy + 3
    assert product_client.delete(f'{URL}/{token_id}').status_code == 200
    assert m.PersonalAccessToken.get_by_id(token_id).revoked_at == first_revocation
    assert audit_rows('auth.personal_token.revoked', 'succeeded').count() == 1
    assert m.AuditState.get_by_id(1).records == occupancy + 5


@pytest.mark.parametrize('occupancy', [198, 199, 200])
def test_revocation_leaves_credential_unchanged_without_enough_audit_capacity(
        product_client, product, audit_on, monkeypatch, occupancy):
    issued = product_client.post(URL, json=body())
    assert issued.status_code == 201
    token_id = issued.json['token']['id']
    monkeypatch.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
    m.AuditState.update(records=occupancy).execute()

    assert product_client.delete(f'{URL}/{token_id}').status_code == 503
    assert m.PersonalAccessToken.get_by_id(token_id).revoked_at is None
    assert not audit_rows('auth.personal_token.revoked').exists()
    assert m.AuditState.get_by_id(1).records == 200


def test_http_completion_failure_rolls_back_issuance_then_retry_delivers_one_token(
        product_client, product, audit_on, monkeypatch):
    cls = type(m.AuditEvent._meta.database)
    execute_sql = cls.execute_sql
    seen = []

    def storage_fault(self, sql, params=None, *args, **kwargs):
        # Fail only the successful completion INSERT; the failed HTTP
        # response can still be audited by the ordinary after-request hook.
        if (sql.startswith('INSERT INTO "audit_events"') and params and
                'request.finished' in params and 'accepted' in params):
            seen.append(self.transaction_depth())
            raise RuntimeError('synthetic audit storage fault')
        return execute_sql(self, sql, params, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(cls, 'execute_sql', storage_fault)
        failed = product_client.post(URL, json=body())
    assert failed.status_code == 503
    assert failed.headers['Cache-Control'] == 'no-store'
    assert 'access_token' not in failed.json
    assert seen == [1]
    assert m.PersonalAccessToken.select().count() == 0
    assert not audit_rows('auth.personal_token.created').exists()
    assert audit_rows('request.finished', 'denied').count() == 1

    retried = product_client.post(URL, json=body())
    assert retried.status_code == 201
    assert retried.headers['Cache-Control'] == 'no-store'
    token = retried.json['access_token']
    row = m.PersonalAccessToken.select().get()
    assert row.id == retried.json['token']['id']
    assert row.token_digest == hashlib.sha256(token.encode()).hexdigest()
    assert audit_rows('auth.personal_token.created', 'succeeded').count() == 1
    assert audit_rows('request.finished', 'accepted').count() == 1
    started, finished = (json.loads(row.payload)['details'] for row in [
        audit_rows('request.started').order_by(m.AuditEvent.created_at.desc()).first(),
        audit_rows('request.finished', 'accepted').get(),
    ])
    assert started['request_id'] == finished['request_id']
    assert finished['http_status'] == 201
    assert all(token not in record.payload for record in m.AuditEvent.select())
    assert token not in product_client.get(URL).text


def test_list_select_count_stays_constant_with_retained_tokens(product_client, product, monkeypatch):
    # Keep both measurements in the same login-activity interval. The
    # periodic activity refresh reads settings independently of token count.
    monkeypatch.setattr(auth, 'monotonic', lambda: 60)
    monkeypatch.setattr(auth, '_last_activity_updates', {})
    assert product_client.get(URL).status_code == 200
    database = m.PersonalAccessToken._meta.database
    execute_sql = database.execute_sql
    reads = []

    def count_selects(sql, *args, **kwargs):
        if sql.lstrip().upper().startswith('SELECT'):
            reads.append(sql)
        return execute_sql(sql, *args, **kwargs)

    monkeypatch.setattr(database, 'execute_sql', count_selects)
    empty = product_client.get(URL)
    assert empty.status_code == 200 and empty.json['tokens'] == []
    empty_count = len(reads)
    now = utc_now()
    marker = service.password_version(m.User.get_by_id(product.admin.user_id))
    # Populate metadata directly, with no synthetic plaintext tokens at rest.
    records = [
        dict(id=str(uuid4()), user_id=product.admin.user_id, group_id=1, name=f'Retained {i}',
             token_digest=hashlib.sha256(str(i).encode()).hexdigest(), password_version=marker,
             security_version=0, scopes='["inventory.read"]', created_at=now,
             expires_at=now+timedelta(days=1), revoked_at=now if i >= 25 else None)
        for i in range(250)
    ]
    for start in range(0, len(records), 50):
        m.PersonalAccessToken.insert_many(records[start:start+50]).execute()
    reads.clear()
    populated = product_client.get(URL)
    assert populated.status_code == 200
    assert len(populated.json['tokens']) == 250
    assert sum(row['available'] for row in populated.json['tokens']) == 25
    assert len(reads) == empty_count
