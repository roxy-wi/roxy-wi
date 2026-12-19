from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from app.modules.db import channel, connection_profiles as store
from app.modules.db.db_model import Backup, GitSetting, S3Backup, Server, Slack
from app.modules.integrations import connection_profiles as profiles, provider_profiles as native
from app.modules.integrations.providers import _channels
from app.modules.server import host_keys
from app.modules.service import profile_lifecycle


ACTOR = dict(group_id=1, role=1, actor_id=1)


def _profile(key, ident, transport='https', **settings):
    payload = dict(group_id=1, name='Synthetic profile', purpose=key, transport=transport,
                   secrets={'token': 'synthetic'}, **settings)
    result = profiles.save(payload, **ACTOR)
    with profiles.write_transaction(group_id=1):
        conn = profiles.bind_use(result['id'], 1, consumer='native_' + key, consumer_id=ident)
        store.pin(1, 'native_' + key, ident, conn.revision)
    return result['id']


def _backup(product, kind):
    node_id = product.server.server_id
    if kind == 's3':
        return S3Backup.create(server_id=str(node_id), s3_server='https://storage.example.test',
                               bucket='fixtures', access_key='local', secret_key='local', time='daily')
    if kind == 'sftp':
        return Backup.create(server_id=str(node_id), rserver='backup.example.test', rpath='/fixtures',
                             type='backup', time='daily', cred_id=11)
    return GitSetting.create(server_id=node_id, service_id=1, time='daily',
                             repo='ssh://git.example.test/fixtures', cred_id=11)


def _server_change(node):
    return dict(hostname=node.hostname, ip=node.ip, cred_id=node.cred_id, group_id=2)


@pytest.mark.parametrize('kind', ['s3', 'sftp', 'git'])
def test_server_move_requires_detached_backup_profiles(product, product_client, monkeypatch, kind):
    backup = _backup(product, kind)
    monkeypatch.setitem(native.registry(), kind, native.Provider(kind, 'https', 'token', lambda _: {}))
    monkeypatch.setattr(host_keys, 'prepare_server', lambda *args: None)
    ident = _profile(kind, backup.id, url='https://backup.example.test/')
    node = product.server

    blocked = product_client.put(f'/server/{node.server_id}', json=_server_change(node))
    assert blocked.status_code == 409, blocked.get_json()
    assert Server.get_by_id(node.server_id).group_id == '1'
    assert store.binding(1, 'native_' + kind, backup.id).profile_id == ident

    with profiles.write_transaction(group_id=1):
        assert profiles.unbind_use(ident, 1, consumer='native_' + kind, consumer_id=backup.id)
    assert product_client.put(f'/server/{node.server_id}', json=_server_change(node)).status_code == 201
    assert Server.get_by_id(node.server_id).group_id == '2'
    profiles.delete(ident, revision=1, **ACTOR)


def test_failed_owner_delete_rolls_back_reference(product, monkeypatch):
    item = Slack.create(group_id=1, chanel_name='alerts', token='local')
    monkeypatch.setitem(native.registry(), 'slack', native.Provider(
        'Slack', 'https', 'token', _channels.owners('slack')))
    ident = _profile('slack', item.id, url='https://example.test/')

    def unavailable(*_):
        assert store.binding(1, 'native_slack', item.id) is None
        raise RuntimeError('simulated delete failure')

    with monkeypatch.context() as patch:
        patch.setattr(channel, 'delete_receiver', unavailable)
        with pytest.raises(RuntimeError, match='simulated delete failure'):
            profile_lifecycle.delete_channel('slack', item.id)
    assert Slack.get_by_id(item.id).token == 'local'
    assert store.binding(1, 'native_slack', item.id).profile_id == ident
    profile_lifecycle.delete_channel('slack', item.id)
    assert Slack.get_or_none(Slack.id == item.id) is None
    profiles.delete(ident, revision=1, **ACTOR)


def test_server_move_serializes_with_group_transaction(product, monkeypatch):
    node = product.server
    transaction = profiles.write_transaction
    attempting = Event()
    observed = []

    @contextmanager
    def track_transaction(*args, **kwargs):
        if kwargs.get('group_id') == 1:
            attempting.set()
        with transaction(*args, **kwargs):
            observed.append(kwargs.get('group_id'))
            yield

    def change_group():
        with product.db.connection_context():
            profile_lifecycle.update_server(
                node, 2, hostname=node.hostname, ip=node.ip, type_ip=0, enable=1,
                master=0, cred=node.cred_id, port=22, desc='', firewall=0, protected=0,
            )

    monkeypatch.setattr(profiles, 'write_transaction', track_transaction)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction(group_id=1):
            future = pool.submit(change_group)
            assert attempting.wait(3)
            assert not future.done()
            assert observed == []
        future.result(timeout=5)
    assert observed == [1, 2]
    assert Server.get_by_id(node.server_id).group_id == '2'


@pytest.mark.parametrize('move_first', [True, False], ids=['move-first', 'assign-first'])
def test_server_move_and_profile_assignment_serialize(product, monkeypatch, move_first):
    from app.modules.integrations.connection_errors import ProfileConflictError
    from app.modules.integrations.providers import _servers
    from app.modules.roxywi.exception import RoxywiConflictError

    node = product.server
    key = 'sample_stats'
    adapter = native.Provider('Sample', 'tcp', 'password', _servers.owners, username=True, owns_server=True)
    monkeypatch.setitem(native.registry(), key, adapter)
    saved = profiles.save(dict(group_id=1, name='Sample', purpose=key, transport='tcp',
                               host=node.ip, port=8123, username='observer', secrets={'password': 'synthetic'}),
                          **ACTOR)
    payload = dict(provider=key, owner=str(node.server_id), owner_identity=node.profile_identity, current=None,
                   profile=dict(profile_id=saved['id'], revision=1))

    def move():
        profile_lifecycle.update_server(
            node, 2, hostname=node.hostname, ip=node.ip, type_ip=0, enable=1,
            master=0, cred=node.cred_id, port=22, desc='', firewall=0, protected=0,
        )

    def assign():
        return native.assign(payload, 1, 1)

    # Pause the winning operation after its checks, before its write. Wait for
    # SQLite to see the competing BEGIN IMMEDIATE on a separate connection.
    checked, competing = Event(), Event()
    module, name = (profile_lifecycle.server, 'update_server') if move_first else (profiles, 'bind_use')
    write = getattr(module, name)

    def synchronized_write(*args, **kwargs):
        checked.set()
        assert competing.wait(5)
        return write(*args, **kwargs)

    def contender():
        with product.db.connection_context():
            def trace(statement):
                if statement.upper().startswith('BEGIN IMMEDIATE'):
                    competing.set()

            product.db.connection().set_trace_callback(trace)
            assert checked.wait(5)
            return assign() if move_first else move()

    monkeypatch.setattr(module, name, synchronized_write)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(contender)
        if move_first:
            move()
            with pytest.raises(ProfileConflictError) as error:
                future.result(timeout=5)
            assert error.value.code == 'stale_revision'
        else:
            assert assign()['status'] == 'saved'
            with pytest.raises(RoxywiConflictError, match='Detach server'):
                future.result(timeout=5)

    assert Server.get_by_id(node.server_id).group_id == ('2' if move_first else '1')
    binding = store.binding(1, 'native_' + key, node.server_id)
    if move_first:
        assert binding is None
        profiles.delete(saved['id'], revision=1, **ACTOR)
    else:
        assert binding.profile_id == saved['id']
        assert binding.pinned_revision == 1
    assert store.binding(2, 'native_' + key, node.server_id) is None
