import pytest

from app.modules.db.db_model import UserGroups
from app.modules.integrations import provider_profiles as native, connection_profiles as profiles
from app.modules.integrations.connection_errors import ProfileValidationError

URL = '/admin/connection-profiles'


@pytest.fixture
def provider(monkeypatch):
    spec = native.Provider('Demo', 'https', 'token', lambda g: {'42': native.Owner('Demo', identity='synthetic-owner')},
                           url='https://demo.example.test/send')
    monkeypatch.setitem(native.registry(), 'demo', spec)
    return dict(name='demo', transport='https', url=spec.url, group_id=1,
                purpose='demo', secrets={'token': 'classified'})


def test_native_pins(product_client, product, provider):
    client = product_client
    response = client.post(URL, json=provider)
    assert response.status_code == 201
    profile_id = response.json['id']
    url = URL + '/bindings'
    ref = dict(profile_id=profile_id, revision=1)
    payload = dict(provider='demo', owner='42', owner_identity='synthetic-owner', current=None, profile=ref)
    assert client.put(url, json=dict(payload, owner='43', owner_identity=None)).status_code == 400
    assert client.put(url, json=payload).status_code == 200
    assert client.put(url, json=payload).status_code == 409
    assert 'classified' not in client.get(url).text
    assert native.active('demo', 2, '42') is None
    target = f'{URL}/{profile_id}'
    assert client.delete(target, json={'revision': 1}).status_code == 409
    assert client.put(target, json=dict(provider, secrets={'token': 'next'}, revision=1)).status_code == 200
    assert native.active('demo', 1, '42').credentials['token'] == 'classified'
    current = next(row['current'] for row in client.get(url).json['bindings'] if row['provider'] == 'demo')
    assert client.put(url, json=dict(payload, profile=None, current=current)).status_code == 200
    assert native.active('demo', 1, '42') is None
    assert client.put(url, json=payload).status_code == 409
    assert native.active('demo', 1, '42') is None


def test_native_identity_and_policy(product, provider):
    actor = dict(group_id=1, role=1, actor_id=1)
    with pytest.raises(ProfileValidationError):
        profiles.save(dict(provider, url='https://elsewhere.test/'), **actor)
    p = profiles.save(provider, **actor)
    with pytest.raises(ProfileValidationError):
        profiles.save(dict(provider, revision=1, purpose='', auth='bearer', secrets={}), profile_id=p['id'], **actor)
    from app.modules.integrations.profile_https import choices
    assert p['id'] not in {row['profile_id'] for row in choices(1)}



def test_provider_group_requires_a_scope_except_for_system_operations(monkeypatch):
    from app.modules.roxywi.exception import RoxywiPermissionError

    token = native.execution_group.set(None)
    try:
        with pytest.raises(RoxywiPermissionError, match='owning group'):
            native.group()
        assert native.group(system=True) == 1
    finally:
        native.execution_group.reset(token)
    token = native.execution_group.set(12)
    try:
        assert native.group() == 12
    finally:
        native.execution_group.reset(token)


def test_stale_assignment_cannot_bind_replacement_slack_channel(product_client, monkeypatch):
    from app.modules.db import channel
    from app.modules.db.db_model import Slack

    def owners(group):
        return {str(row.id): native.Owner(row.chanel_name, identity=row.profile_identity)
                for row in channel.get_user_receiver_by_group('slack', group)}

    monkeypatch.setitem(native.registry(), 'slack', native.Provider('Slack', 'https', 'token', owners))
    first = Slack.create(group_id=1, chanel_name='alerts', token='local')
    saved = product_client.post(URL, json=dict(name='Slack', group_id=1, purpose='slack', transport='https',
                                               url='https://example.test/', secrets={'token': 'synthetic'}))
    assert saved.status_code == 201
    url = URL + '/bindings'

    def form():
        rows = product_client.get(url).json['bindings']
        row = next(r for r in rows if r['provider'] == 'slack' and r['owner'] == str(first.id))
        return dict(provider=row['provider'], owner=row['owner'], owner_identity=row['owner_identity'],
                    current=row['current'], profile=dict(profile_id=saved.json['id'], revision=1))

    stale = form()
    assert stale['current'] is None
    assert stale['owner_identity'] == first.profile_identity
    channel.delete_receiver('slack', first.id)
    replacement = Slack.create(group_id=1, chanel_name='different', token='other')
    assert replacement.id == first.id
    assert replacement.profile_identity != stale['owner_identity']

    response = product_client.put(url, json=stale)
    assert response.status_code == 409
    assert response.json['code'] == 'stale_revision'
    assert native.active('slack', 1, replacement.id) is None
    fresh = form()
    assert fresh['current'] is None
    assert fresh['owner_identity'] == replacement.profile_identity
    assert product_client.put(url, json=fresh).status_code == 200
    assert native.active('slack', 1, replacement.id).profile_id == saved.json['id']


def test_provider_bindings_require_admin_with_stable_code(product_client, product):
    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    for response in (product_client.get(URL + '/bindings'), product_client.put(URL + '/bindings', json={})):
        assert response.status_code == 403
        assert response.json == {'status': 'failed', 'error': '403 Forbidden: bad permission', 'code': 'forbidden'}
        assert response.headers['Cache-Control'] == 'no-store'
