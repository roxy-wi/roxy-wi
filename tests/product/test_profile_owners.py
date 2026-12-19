from app.modules.db import channel, profile_owners
from app.modules.service import profile_lifecycle
from app.modules.db.db_model import Slack
from app.modules.integrations import provider_profiles as native, connection_profiles as profiles
from app.modules.integrations.providers import _channels


def test_delete_releases_channel(product, monkeypatch):
    item = Slack.create(group_id=1, chanel_name='alerts', token='local')
    monkeypatch.setitem(native.registry(), 'slack', native.Provider(
        'Slack', 'https', 'token', _channels.owners('slack')))
    assert item.id in {r.id for r in profile_owners.channels('slack', 1)}
    assert item.id not in {r.id for r in profile_owners.channels('slack', 2)}
    saved = profiles.save(dict(group_id=1, name='test', purpose='slack', transport='https',
                               url='https://example.test/', secrets={'token': 'secret'}),
                          group_id=1, role=1, actor_id=1)
    native.assign(dict(provider='slack', owner=str(item.id), owner_identity=item.profile_identity, current=None,
                       profile=dict(profile_id=saved['id'], revision=1)), 1, 1)
    profile_lifecycle.delete_channel('slack', item.id)
    assert native.active('slack', 1, item.id) is None
    profiles.delete(saved['id'], group_id=1, role=1, actor_id=1, revision=1)


def test_server_adapter_can_be_installed_alone(product, monkeypatch):
    from app.modules.db.db_model import Server
    from app.modules.integrations.providers import _servers

    node = Server.create(hostname='stats-test', ip='192.0.2.173', group_id='1')
    key = 'sample_stats'
    local = (8080, 'local', 'original')
    assert _servers.statistics(node, key, *local) == local
    adapter = native.Provider('Sample', 'tcp', 'password', _servers.owners, username=True,
                              owns_server=True, http_stats=True)
    monkeypatch.setitem(native.registry(), key, adapter)
    assert _servers.statistics(node, key, *local) == local
    actor = dict(group_id=1, role=1, actor_id=1)
    saved = profiles.save(dict(group_id=1, name='Sample', purpose=key, transport='tcp',
                               host=node.ip, port=8123, username='observer', secrets={'password': 'synthetic'}),
                          **actor)
    native.assign(dict(provider=key, owner=str(node.server_id), owner_identity=node.profile_identity, current=None,
                       profile=dict(profile_id=saved['id'], revision=1)), 1, 1)
    assert _servers.has_profiles(node)
    assert _servers.statistics(node, key, *local) == (8123, 'observer', 'synthetic')
    assert _servers.statistics(node, 'uninstalled', *local) == local
    with profile_lifecycle.locked_server(node) as row:
        assert profile_lifecycle.delete_server(row)
    assert not _servers.has_profiles(node)
    profiles.delete(saved['id'], revision=1, **actor)
