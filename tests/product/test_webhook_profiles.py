import hashlib
import hmac
import importlib
import json

import pytest
from peewee import SqliteDatabase

from app.modules.change import automation
from app.modules.db.db_model import ConfigChangeWebhook, ConfigChangeDelivery, ConnectionProfileUse
from app.modules.integrations import connection_profiles, profile_https
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiPermissionError


API = '/changes/api/webhooks'
ACTOR = dict(group_id=1, role=1, actor_id=1)


def webhook_profile(group_id=1):
    settings = dict(name='Receiver', group_id=group_id, transport='https', url='https://hooks.example.test/events',
                    auth='bearer', secrets={'token': 'synthetic-bearer'})
    saved = connection_profiles.save(settings, **ACTOR)
    return dict(name='Events', url=settings['url'], profile=dict(profile_id=saved['id'], revision=1)), settings


def test_profile_webhook_scopes_and_rolls_back_binding(product_client, product):
    foreign, _ = webhook_profile(2)
    assert product_client.post(API, json=foreign).status_code == 404
    body, _ = webhook_profile()
    assert product_client.post(API, json=dict(body, url=body['url'] + '/other')).status_code == 400
    assert product_client.post(API, json=dict(body, verify_tls=False)).status_code == 400
    assert not ConfigChangeWebhook.select().exists()
    assert not ConnectionProfileUse.select().exists()
    row = product_client.post(API, json=body)
    assert row.status_code == 201, row.text
    endpoint = f"{API}/{row.json['data']['id']}"
    assert product_client.put(endpoint, json=dict(url='https://other.example.test/')).status_code == 400
    assert product_client.put(endpoint, json=dict(verify_tls=False)).status_code == 400
    assert product_client.put(endpoint, json=dict(profile=None)).status_code == 200
    assert not ConnectionProfileUse.select().exists()


def test_webhook_queue_preserves_pin_and_hmac_and_blocks_retarget(product_client, product, monkeypatch):
    body, settings = webhook_profile(0)
    result = product_client.post(API, json=dict(body, secret='synthetic-signing'))
    assert result.status_code == 201, result.text
    assert 'synthetic' not in result.text
    ident = result.json['data']['id']
    endpoint = f'{API}/{ident}'
    pin = body['profile']
    assert product_client.post(endpoint + '/test').status_code == 200
    delivery = ConfigChangeDelivery.select().get()
    assert 'synthetic' not in delivery.payload
    connection_profiles.save(dict(settings, revision=1, secrets={'token': 'updated'}),
                             profile_id=pin['profile_id'], **ACTOR)
    captured = []

    def post(connection, **kwargs):
        captured.append(connection.credentials['token'])
        assert kwargs['method'] == 'POST'
        event = json.loads(kwargs['body'])
        assert event['type'] == 'webhook.test' and 'binding' not in event
        signature = hmac.new(b'synthetic-signing', kwargs['body'], hashlib.sha256).hexdigest()
        assert kwargs['headers']['X-Roxy-WI-Signature'] == 'sha256=' + signature
        with pytest.raises(RoxywiPermissionError):
            kwargs['check_address']('127.0.0.1')
        return 204, b''

    monkeypatch.setattr(profile_https, 'request', post)
    assert automation._send_webhook(delivery, json.loads(delivery.payload)) == 204
    assert captured == ['synthetic-bearer']
    with pytest.raises(RoxywiConflictError):
        connection_profiles.delete(pin['profile_id'], revision=2, **ACTOR)
    assert product_client.put(endpoint, json=dict(profile=dict(pin, revision=2))).status_code == 200
    with pytest.raises(RoxywiConflictError, match='changed'):
        automation._send_webhook(delivery, json.loads(delivery.payload))
    assert captured == ['synthetic-bearer']
    assert product_client.delete(endpoint).status_code == 200
    connection_profiles.delete(pin['profile_id'], revision=2, **ACTOR)


def test_webhook_binding_migration_is_repeatable_and_keeps_local_rows():
    migration = importlib.import_module('app.modules.db.migrations.20261215010000_webhook_profile')
    database = SqliteDatabase(':memory:')
    with database, database.bind_ctx([ConfigChangeWebhook], bind_refs=False, bind_backrefs=False):
        database.execute_sql('CREATE TABLE config_change_webhooks (id INTEGER PRIMARY KEY, url TEXT)')
        database.execute_sql("INSERT INTO config_change_webhooks VALUES (1, 'https://local.example.test/')")
        migration.up()
        migration.up()
        assert database.execute_sql('SELECT url, profile_binding FROM config_change_webhooks').fetchone() == (
            'https://local.example.test/', None)


def test_webhook_failed_delivery_does_not_disclose_credentials(product_client, product, monkeypatch):
    body, _ = webhook_profile()
    created = product_client.post(API, json=body).json['data']
    assert product_client.post(f"{API}/{created['id']}/test").status_code == 200
    delivery = ConfigChangeDelivery.select().get()

    def fail(*args, **kwargs):
        raise ValueError('synthetic-bearer')

    monkeypatch.setattr(profile_https, 'request', fail)
    with pytest.raises(RoxywiConflictError) as error:
        automation._send_webhook(delivery, json.loads(delivery.payload))
    assert 'synthetic-bearer' not in str(error.value)
    assert product_client.put(f"{API}/{created['id']}", json=dict(profile=None)).status_code == 200
    with pytest.raises(RoxywiConflictError, match='changed'):
        automation._send_webhook(delivery, json.loads(delivery.payload))
