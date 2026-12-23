import pytest

from app.modules.db.db_model import InstallationTasks, UserGroups
from app.modules.service.haproxy_releases import Target


DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')
UNKNOWN = Target('unknown', '1', '', 'x86_64', '')


def test_release_list_reads_only_the_authorized_target(product_client, product, monkeypatch):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    probed = []
    def inspect(ip):
        probed.append(ip)
        return DEBIAN, ['1:3.0.12-2']
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    private = product_client.get(f'/install/haproxy/releases/{product.other.server_id}')
    assert private.status_code == 403
    assert not probed
    response = product_client.get(f'/install/haproxy/releases/{product.server.server_id}')
    assert response.status_code == 200
    assert probed == [product.server.ip]
    result = {choice['version']: choice for choice in response.json['choices']}
    assert result['3.0']['availability'] == 'configured'
    assert result['3.4']['availability'] == 'optional_source'
    assert result['2.8']['availability'] == 'unavailable'


@pytest.mark.parametrize('target,version,opt_in,message', [
    (ROCKY, '3.4', True, 'not available'),
    (ROCKY, '2.8', True, 'not supported'),
    (UNKNOWN, 'system', False, 'refresh server information'),
    (DEBIAN, '3.4', False, 'explicit authorization'),
])
def test_unavailable_or_unapproved_selection_is_not_queued(
        product_client, product, monkeypatch, target, version, opt_in, message):
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target',
                        lambda *_: (target, ['2.8.12'] if target == ROCKY else []))
    before = InstallationTasks.select().count()
    response = product_client.post(f'/install/haproxy/{product.server.server_id}', json={
        'services': {'haproxy': {'container_engine': 'native', 'enabled': True}},
        'servers': [{'id': product.server.server_id, 'version': version, 'configure_haproxy_apt': opt_in}],
    })
    assert response.status_code == 400
    assert message in response.json['error']
    assert InstallationTasks.select().count() == before


@pytest.mark.parametrize('body', [{}, {'docker': 0}, {'servers': [{'id': 11, 'version': 'system'}]}])
def test_legacy_native_install_defaults_to_system(product_client, product, monkeypatch, body):
    from app.modules.operations.queue import deserialize_operation_payload
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    response = product_client.post('/api/service/haproxy/11/install', json=body)
    assert response.status_code == 201, response.text
    task = InstallationTasks.get_by_id(response.json['tasks_ids'][0])
    inv = deserialize_operation_payload(task.operation_payload)['inventory']
    assert inv['server']['hosts'][product.server.ip]['HAPVER'] == 'system'


def test_apt_source_consent_is_bound_to_current_target(product_client, product, monkeypatch):
    ubuntu = Target('ubuntu', '26.04', 'resolute', 'x86_64', 'apt')
    targets = [DEBIAN]
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (targets[0], ['3.0.12']))
    endpoint = f'/install/haproxy/{product.server.server_id}'
    choices_url = f'/install/haproxy/releases/{product.server.server_id}'
    choice = next(x for x in product_client.get(choices_url).json['choices'] if x['version'] == '3.4')
    body = {'services': {'haproxy': {'container_engine': 'native', 'enabled': True}},
            'servers': [{'id': product.server.server_id, 'version': '3.4', 'configure_haproxy_apt': True}]}
    before = InstallationTasks.select().count()
    assert product_client.post(endpoint, json=body).status_code == 400  # bare boolean is not enough
    body['servers'][0]['haproxy_apt_consent'] = choice['consent']
    targets[0] = ubuntu
    response = product_client.post(endpoint, json=body)
    assert response.status_code == 400 and 'review the source again' in response.json['error']
    assert InstallationTasks.select().count() == before
    new_choice = next(x for x in product_client.get(choices_url).json['choices'] if x['version'] == '3.4')
    assert new_choice['consent'] != choice['consent']
    body['servers'][0]['haproxy_apt_consent'] = new_choice['consent']
    assert product_client.post(endpoint, json=body).status_code == 202
    assert InstallationTasks.select().count() == before + 1


@pytest.mark.parametrize('update', [False, True])
def test_bad_second_cluster_target_cannot_save_or_queue(product_client, product, monkeypatch, update):
    from app.modules.db.db_model import HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, Server
    other = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                          group_id=1, cred_id=11, haproxy=1, nginx=1)
    body = {'name': 'Target validation', 'description': 'Valid description', 'servers': [
        {'id': product.server.server_id, 'master': True, 'eth': 'eth0'},
        {'id': other.server_id, 'master': False, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'}}, 'reconfigure': False}
    url = '/api/ha/cluster'
    if update:
        initial = product_client.post(url, json=body)
        assert initial.status_code == 201, initial.text
        url += f"/{initial.json['id']}"
        body['description'] = 'Should not save'
    tables = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, InstallationTasks]
    before = [list(model.select().dicts()) for model in tables]
    probes = []
    def inspect(ip):
        probes.append(ip)
        return (DEBIAN, ['3.0.12']) if ip == product.server.ip else (UNKNOWN, [])
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    body['reconfigure'] = True
    response = product_client.open(url, method='PUT' if update else 'POST', json=body)
    assert response.status_code == 400, response.text
    assert probes == [product.server.ip, other.ip]
    assert [list(model.select().dicts()) for model in tables] == before


@pytest.mark.parametrize('major,accepted', [('10', False), ('11', True)])
def test_podman_catalog_and_queue_share_debian_floor(product_client, product, monkeypatch, major, accepted):
    target = Target('debian', major, 'synthetic', 'x86_64', 'apt')
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (target, []))
    response = product_client.get(f'/install/haproxy/releases/{product.server.server_id}?engine=podman')
    assert bool(response.json['choices']) is accepted
    before = InstallationTasks.select().count()
    response = product_client.post(f'/install/haproxy/{product.server.server_id}', json={
        'services': {'haproxy': {'container_engine': 'podman', 'enabled': True}},
        'servers': [{'id': product.server.server_id, 'version': '3.4'}]})
    assert response.status_code == (202 if accepted else 400), response.text
    assert InstallationTasks.select().count() == before + int(accepted)


@pytest.mark.parametrize('cluster', [False, True])
def test_release_selection_exposes_only_known_public_messages(product_client, product, monkeypatch, cluster):
    from app.modules.service.haproxy_releases import ReleaseSelectionError
    from app.modules.db.db_model import HaCluster

    def inspect(_ip):
        raise ReleaseSelectionError('synthetic-internal-detail')

    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    before = (HaCluster.select().count(), InstallationTasks.select().count())
    if cluster:
        response = product_client.post('/api/ha/cluster', json={
            'name': 'Target validation', 'description': 'Valid description', 'servers': [
                {'id': product.server.server_id, 'master': True, 'eth': 'eth0'}],
            'services': {'haproxy': {'enabled': True, 'container_engine': 'native'}},
            'reconfigure': True,
        })
    else:
        response = product_client.post(f'/api/service/haproxy/{product.server.server_id}/install', json={})
    assert response.status_code == 400, response.text
    assert response.json['error'] == 'Invalid HAProxy release selection'
    assert 'synthetic-internal-detail' not in response.text
    assert (HaCluster.select().count(), InstallationTasks.select().count()) == before


def _approved_apt_body(client, server):
    choice = next(x for x in client.get(f'/install/haproxy/releases/{server.server_id}').json['choices']
                  if x['version'] == '3.4')
    return {'services': {'haproxy': {'container_engine': 'native', 'enabled': True}},
            'servers': [{'id': server.server_id, 'version': '3.4', 'configure_haproxy_apt': True,
                         'haproxy_apt_consent': choice['consent']}]}


@pytest.mark.parametrize('when', ['during-probe', 'after-inventory'])
def test_apt_consent_cannot_move_to_another_ip(product_client, product, monkeypatch, when):
    from app.modules.db.db_model import Server
    from app.modules.service import installation

    server = product.server
    initial_ip = server.ip
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    body = _approved_apt_body(product_client, server)
    changed = []

    def move():
        Server.update(ip='192.0.2.92').where(Server.server_id == server.server_id).execute()
        changed.append(True)

    if when == 'during-probe':
        def inspect(ip):
            assert ip == initial_ip
            move()
            return DEBIAN, ['3.0.12']
        monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    else:
        build = installation.generate_haproxy_inv
        def generate(data, service):
            inventory, ips = build(data, service)
            assert ips == [initial_ip]
            assert inventory['server']['hosts'][initial_ip]['HAPROXY_APT_REPOSITORY'] is True
            move()
            return inventory, ips
        monkeypatch.setattr(installation, 'generate_haproxy_inv', generate)
    before = InstallationTasks.select().count()
    response = product_client.post(f'/api/service/haproxy/{server.server_id}/install', json=body)
    assert changed == [True]
    assert response.status_code == 400, response.text
    assert 'server address changed' in response.json['error']
    assert InstallationTasks.select().count() == before


@pytest.mark.parametrize('engine', ['native', 'docker', 'podman'])
@pytest.mark.parametrize('change', ['moved', 'reused', 'replaced', 'legacy', 'legacy-registration', 'unchanged'])
def test_haproxy_worker_verifies_saved_server_binding(product_client, product, monkeypatch, engine, change):
    from app.modules.db.db_model import Server
    from app.modules.operations import queue, worker
    from app.modules.service import installation

    server = product.server
    address = server.ip
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    if engine == 'native':
        body = _approved_apt_body(product_client, server)
    else:
        body = {'services': {'haproxy': {'container_engine': engine, 'enabled': True}},
                'servers': [{'id': server.server_id, 'version': '3.4'}]}
    response = product_client.post(f'/api/service/haproxy/{server.server_id}/install', json=body)
    assert response.status_code == 201, response.text
    task = InstallationTasks.get_by_id(response.json['tasks_ids'][0])
    payload = queue.deserialize_operation_payload(task.operation_payload)
    host = payload['inventory']['server']['hosts'][address]
    assert host['HAPROXY_SERVER_ID'] == server.server_id
    assert host['HAPROXY_SERVER_IP'] == address
    assert host['HAPROXY_SERVER_REGISTRATION'] == server.registration_key
    assert payload['success_action']['request']['servers'][0]['haproxy_approved_registration'] == server.registration_key
    assert payload['success_action']['request']['servers'][0]['haproxy_approved_ip'] == address
    assert host['HAPROXY_APT_REPOSITORY'] is (engine == 'native')
    if change == 'legacy':
        # Pre-upgrade jobs had no target information or approved ID/IP.
        for key in ('HAPROXY_SERVER_ID', 'HAPROXY_SERVER_IP', 'HAPROXY_SERVER_REGISTRATION', 'HAPROXY_TARGET',
                    'HAPROXY_APT_REPOSITORY', 'HAPROXY_SOURCE', 'HAPROXY_IMAGE'):
            host.pop(key)
        node = payload['success_action']['request']['servers'][0]
        for key in ('haproxy_approved_ip', 'haproxy_approved_registration', 'haproxy_target', 'haproxy_source', 'haproxy_image',
                    'configure_haproxy_apt', 'haproxy_apt_consent'):
            node.pop(key, None)
        host['HAPVER'] = node['version'] = '3.3.1-1'
        if engine == 'podman':
            host['IMAGE'] = 'docker.io/haproxytech/haproxy-alpine:3.3.1'
        InstallationTasks.update(operation_payload=queue.serialize_operation_payload(payload)).where(
            InstallationTasks.id == task.id).execute()
    elif change == 'legacy-registration':
        host.pop('HAPROXY_SERVER_REGISTRATION')
        payload['success_action']['request']['servers'][0].pop('haproxy_approved_registration')
        InstallationTasks.update(operation_payload=queue.serialize_operation_payload(payload)).where(
            InstallationTasks.id == task.id).execute()
    elif change in {'moved', 'reused'}:
        Server.update(ip='192.0.2.92').where(Server.server_id == server.server_id).execute()
        if change == 'reused':
            Server.create(server_id=33, hostname='Reused old address', ip=address,
                          group_id=1, cred_id=11, haproxy=1)
    elif change == 'replaced':
        Server.delete_by_id(server.server_id)
        replacement = Server.create(server_id=server.server_id, hostname='Replaced registration', ip=address,
                                    group_id=1, cred_id=11, haproxy=1)
        assert replacement.registration_key != server.registration_key
    calls = []
    def run(inv, ips, role):
        calls.append((ips, role))
        return {}
    monkeypatch.setattr(installation, 'run_ansible', run)
    assert worker.claim_operation(task.operation_id, task.id) == (True, 'running')
    result = worker.execute_operation(task.operation_id, task.id)
    saved = InstallationTasks.get_by_id(task.id)
    if change == 'unchanged':
        assert result == saved.status == 'completed'
        assert calls == [([address], 'podman_proxy' if engine == 'podman' else 'haproxy')]
    else:
        assert result == saved.status == 'failed' and calls == []
        assert ('resubmit' if change in {'legacy', 'legacy-registration'} else 'server registration changed' if change == 'replaced' else 'server address changed') in saved.error


@pytest.mark.parametrize('update', [False, True])
def test_cluster_address_change_during_second_probe_leaves_state_unchanged(product_client, product, monkeypatch, update):
    from app.modules.db.db_model import HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, Server

    second = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                           group_id=1, cred_id=11, haproxy=1, nginx=1)
    body = {'name': 'Target validation', 'description': 'Valid description', 'servers': [
        {'id': product.server.server_id, 'master': True, 'eth': 'eth0'},
        {'id': second.server_id, 'master': False, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'}}, 'reconfigure': False}
    url = '/api/ha/cluster'
    if update:
        initial = product_client.post(url, json=body)
        assert initial.status_code == 201, initial.text
        url += f"/{initial.json['id']}"
        body['description'] = 'Should not save'
    tables = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, InstallationTasks]
    before = [list(model.select().dicts()) for model in tables]
    probes = []
    def inspect(ip):
        probes.append(ip)
        if ip == second.ip:
            Server.update(ip='192.0.2.92').where(Server.server_id == product.server.server_id).execute()
        return DEBIAN, ['3.0.12']
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    body['reconfigure'] = True
    response = product_client.open(url, method='PUT' if update else 'POST', json=body)
    assert response.status_code == 400, response.text
    assert 'server address changed' in response.json['error']
    assert probes == [product.server.ip, second.ip]
    assert [list(model.select().dicts()) for model in tables] == before


def test_worker_rechecks_binding_after_local_ansible_setup(product_client, product, monkeypatch):
    from app.modules.db.db_model import Server
    from app.modules.operations import worker
    from app.modules.service import installation

    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    response = product_client.post('/api/service/haproxy/11/install', json=_approved_apt_body(product_client, product.server))
    assert response.status_code == 201, response.text
    task = InstallationTasks.get_by_id(response.json['tasks_ids'][0])
    calls = []
    def move():
        Server.update(ip='192.0.2.92').where(Server.server_id == product.server.server_id).execute()
        calls.append('local setup')
    def forbidden(*args, **kwargs):
        pytest.fail('A changed binding must not open an SSH connection or run Ansible')
    monkeypatch.setattr(installation.server_mod, 'start_ssh_agent', lambda: {'pid': 'synthetic', 'socket': 'synthetic'})
    monkeypatch.setattr(installation.server_mod, 'stop_ssh_agent', lambda *_: None)
    monkeypatch.setattr(installation, '_prepare_ansible_runtime_dirs', lambda: {})
    monkeypatch.setattr(installation, '_install_ansible_collections', move)
    monkeypatch.setattr(installation, 'return_ssh_keys_path', forbidden)
    monkeypatch.setattr(installation, '_ansible_runner', forbidden)
    assert worker.claim_operation(task.operation_id, task.id) == (True, 'running')
    assert worker.execute_operation(task.operation_id, task.id) == 'failed'
    assert calls == ['local setup']
    assert 'server address changed' in InstallationTasks.get_by_id(task.id).error


def test_apt_consent_does_not_authorize_replaced_server_same_id_and_address(product_client, product, monkeypatch):
    from app.modules.db.db_model import Server
    server = product.server
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    body = _approved_apt_body(product_client, server)
    Server.delete_by_id(server.server_id)
    replacement = Server.create(server_id=server.server_id, hostname='Another registration', ip=server.ip,
                                group_id=1, cred_id=11, haproxy=1)
    assert replacement.registration_key != server.registration_key
    before = InstallationTasks.select().count()
    response = product_client.post(f'/install/haproxy/{server.server_id}', json=body)
    assert response.status_code == 400, response.text
    assert 'review the source again' in response.json['error']
    assert InstallationTasks.select().count() == before
    fresh = _approved_apt_body(product_client, replacement)
    assert product_client.post(f'/install/haproxy/{replacement.server_id}', json=fresh).status_code == 202


@pytest.mark.parametrize('during_probe', ['preview', 'submit'])
def test_registration_change_during_target_probe_rejected(product_client, product, monkeypatch, during_probe):
    from app.modules.db.db_model import Server
    server = product.server
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    body = _approved_apt_body(product_client, server)

    def inspect(_address):
        Server.update(registration_key='b'*32).where(Server.server_id == server.server_id).execute()
        return DEBIAN, ['3.0.12']

    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    if during_probe == 'preview':
        response = product_client.get(f'/install/haproxy/releases/{server.server_id}')
        assert response.status_code == 200 and not response.json['choices']
    else:
        response = product_client.post(f'/install/haproxy/{server.server_id}', json=body)
        assert response.status_code == 400 and 'registration changed' in response.json['error']
    assert InstallationTasks.select().count() == 0


@pytest.mark.parametrize('status', ['created', 'published', 'running'])
def test_duplicate_haproxy_active_task_rejected_and_retry_after_terminal(product_client, product, monkeypatch, status):
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    body = _approved_apt_body(product_client, product.server)
    endpoint = f'/install/haproxy/{product.server.server_id}'
    first = product_client.post(endpoint, json=body)
    assert first.status_code == 202, first.text
    task_id = first.json['tasks_ids'][0]
    InstallationTasks.update(status=status).where(InstallationTasks.id == task_id).execute()
    response = product_client.post(endpoint, json=body)
    assert response.status_code == 409, response.text
    assert InstallationTasks.select().count() == 1
    assert product_client.get(f'/install/haproxy/releases/{product.server.server_id}').json['active_tasks'] == [task_id]
    InstallationTasks.update(status='failed').where(InstallationTasks.id == task_id).execute()
    assert product_client.post(endpoint, json=body).status_code == 202
    assert InstallationTasks.select().count() == 2


def test_haproxy_enqueue_check_is_atomic_without_shared_file_lock(app, product_client, product, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager, nullcontext
    import threading
    from app.modules.service import installation, haproxy_install_mode
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    body = _approved_apt_body(product_client, product.server)
    endpoint = f'/install/haproxy/{product.server.server_id}'
    ready = threading.Barrier(2)
    reserve = installation._reserve_haproxy_enqueue

    @contextmanager
    def simultaneous(*args, **kwargs):
        ready.wait(timeout=15)
        with reserve(*args, **kwargs):
            yield

    # Simulate two controllers with independent local lock paths, sharing SQLite.
    monkeypatch.setattr(haproxy_install_mode, 'guard', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(installation, '_reserve_haproxy_enqueue', simultaneous)

    def send():
        with app.test_client() as client:
            assert client.post('/login', json={'login': 'admin', 'pass': 'TestBootstrapPassword!', 'next': '/admin'}).status_code == 200
            client.environ_base['HTTP_X_CSRF_TOKEN'] = client.get_cookie('csrf_access_token').value
            client.environ_base['HTTP_ACCEPT'] = 'application/json'
            response = client.post(endpoint, json=body)
            return response.status_code, response.json

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(status for status, _ in results) == [202, 409], results
    assert InstallationTasks.select().count() == 1


def test_cluster_with_active_haproxy_install_does_not_save_or_queue(product_client, product, monkeypatch):
    from app.modules.db.db_model import HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    first = product_client.post(f'/install/haproxy/{product.server.server_id}', json=_approved_apt_body(product_client, product.server))
    assert first.status_code == 202
    tables = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, InstallationTasks]
    before = [list(model.select().dicts()) for model in tables]
    response = product_client.post('/api/ha/cluster', json={
        'name': 'Duplicate installation', 'servers': [{'id': product.server.server_id, 'master': True, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'}}, 'reconfigure': True})
    assert response.status_code == 409, response.text
    assert [list(model.select().dicts()) for model in tables] == before


@pytest.mark.parametrize('engine', ['docker', 'podman'])
def test_active_native_install_blocks_container_install_on_same_host(product_client, product, monkeypatch, engine):
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    endpoint = f'/install/haproxy/{product.server.server_id}'
    assert product_client.post(endpoint, json=_approved_apt_body(product_client, product.server)).status_code == 202
    response = product_client.post(endpoint, json={
        'services': {'haproxy': {'container_engine': engine, 'enabled': True}},
        'servers': [{'id': product.server.server_id, 'version': '3.4'}]})
    assert response.status_code == 409, response.text
    assert InstallationTasks.select().count() == 1


@pytest.mark.parametrize('update', [False, True])
@pytest.mark.parametrize('compete', [False, True])
def test_cluster_late_installation_conflict_is_atomic(app, product_client, product, monkeypatch, update, compete):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from threading import get_ident
    from app.modules.db.db_model import (
        HaCluster, HaClusterRouter, HaClusterService, HaClusterSlave, HaClusterVip, HaClusterVirt, Server,
    )
    from app.modules.service import installation, haproxy_install_mode
    from app.modules.operations.queue import deserialize_operation_payload

    second = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                           group_id=1, cred_id=11, haproxy=1, nginx=1)
    body = {'name': 'Target validation', 'description': 'Original description', 'vip': '192.0.2.90', 'virt_server': True, 'servers': [
        {'id': product.server.server_id, 'master': True, 'eth': 'eth0'},
        {'id': second.server_id, 'master': False, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'},
                     'nginx': {'enabled': True}, 'apache': {'enabled': False}}, 'reconfigure': False}
    url = '/api/ha/cluster'
    if update:
        initial = product_client.post(url, json=body)
        assert initial.status_code == 201, initial.text
        url += f"/{initial.json['id']}"
        body['description'] = 'Should save only if all jobs are accepted'
        body['servers'][1]['eth'] = 'eth1'
    body['reconfigure'] = True
    models = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, HaClusterVip, HaClusterVirt, Server]
    snapshot = lambda: [list(m.select().dicts()) for m in models]
    before = snapshot()
    initial_ids = {row.id for row in InstallationTasks.select()}
    request_thread = get_ident()
    active = installation.active_haproxy_installations
    probes, competitor = [], []

    def inspect(ip):
        assert not Server._meta.database.in_transaction(), 'Remote probe inside write transaction'
        probes.append(ip)
        return DEBIAN, ['3.0.12']

    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    # Independent controllers share the SQLite database but not local mode locks.
    monkeypatch.setattr(haproxy_install_mode, 'guard', lambda *_args, **_kwargs: nullcontext())

    def send_competing_installation():
        with app.test_client() as client:
            assert client.post('/login', json={'login': 'admin', 'pass': 'TestBootstrapPassword!', 'next': '/admin'}).status_code == 200
            client.environ_base['HTTP_X_CSRF_TOKEN'] = client.get_cookie('csrf_access_token').value
            client.environ_base['HTTP_ACCEPT'] = 'application/json'
            response = client.post(f'/install/haproxy/{second.server_id}', json={
                'services': {'haproxy': {'enabled': True, 'container_engine': 'native'}},
                'servers': [{'id': second.server_id, 'version': 'system'}],
            })
            assert response.status_code == 202, response.text
            return response.json['tasks_ids'][0]

    with ThreadPoolExecutor(max_workers=1) as pool:
        def after_check(server_ids, *, locking=False):
            result = active(server_ids, locking=locking)
            if compete and not locking and get_ident() == request_thread and not competitor:
                assert not result
                assert not Server._meta.database.in_transaction()
                competitor.append(pool.submit(send_competing_installation).result(timeout=15))
            return result
        monkeypatch.setattr(installation, 'active_haproxy_installations', after_check)
        response = product_client.open(url, method='PUT' if update else 'POST', json=body)
    assert response.status_code == (409 if compete else 202 if update else 201), response.text
    assert probes[:2] == [product.server.ip, second.ip]
    new_tasks = list(InstallationTasks.select().where(InstallationTasks.id.not_in(initial_ids)))
    if compete:
        assert snapshot() == before
        assert [task.id for task in new_tasks] == competitor
        assert new_tasks[0].service_name == 'Haproxy' and new_tasks[0].server_ids == [second.server_id]
        assert new_tasks[0].status == 'created'
        assert deserialize_operation_payload(new_tasks[0].operation_payload)['server_ips'] == [second.ip]
    else:
        assert snapshot() != before
        assert set(response.json['tasks_ids']) == {row.id for row in new_tasks}
        assert [row.service_name for row in new_tasks] == ['Keepalived', 'Haproxy', 'Nginx']
        assert all(row.status == 'created' and set(row.server_ids) == {product.server.server_id, second.server_id}
                   for row in new_tasks)


@pytest.mark.parametrize('update', [False, True])
def test_cluster_rolls_back_already_inserted_jobs_on_late_queue_failure(product_client, product, monkeypatch, update):
    from app.modules.db.db_model import (
        HaCluster, HaClusterRouter, HaClusterService, HaClusterSlave, HaClusterVip, HaClusterVirt, Server,
    )
    from app.modules.operations import queue
    second = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                           group_id=1, cred_id=11, haproxy=1, nginx=1)
    body = {'name': 'Target validation', 'description': 'Original description', 'vip': '192.0.2.90',
        'servers': [{'id': product.server.server_id, 'master': True, 'eth': 'eth0'},
                    {'id': second.server_id, 'master': False, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'},
                     'nginx': {'enabled': True}, 'apache': {'enabled': False}}, 'reconfigure': False}
    url = '/api/ha/cluster'
    if update:
        initial = product_client.post(url, json=body)
        assert initial.status_code == 201, initial.text
        url += f"/{initial.json['id']}"
        body['description'] = 'Should not save'
        body['servers'][1]['eth'] = 'eth1'
    body['reconfigure'] = True
    models = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, HaClusterVip, HaClusterVirt, Server, InstallationTasks]
    snapshot = lambda: [list(m.select().dicts()) for m in models]
    before = snapshot()
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    create = queue.create_ansible_task
    inserted = []

    def fail_late(**kwargs):
        assert InstallationTasks._meta.database.in_transaction()
        if kwargs['service_name'] == 'Nginx':
            assert [name for name, _ in inserted] == ['Keepalived', 'Haproxy']
            assert all(InstallationTasks.get_by_id(ident).status == 'created' for _, ident in inserted)
            raise RuntimeError('synthetic late queue insertion failed')
        ident = create(**kwargs)
        inserted.append((kwargs['service_name'], ident))
        return ident

    monkeypatch.setattr(queue, 'create_ansible_task', fail_late)
    response = product_client.open(url, method='PUT' if update else 'POST', json=body)
    assert response.status_code == 500, response.text
    assert len(inserted) == 2
    assert snapshot() == before
    assert 'synthetic late queue insertion failed' not in response.text


@pytest.mark.parametrize('update', [False, True])
def test_cluster_registration_changed_after_probe_is_rechecked_under_db_lock(product_client, product, monkeypatch, update):
    from app.modules.db.db_model import HaCluster, HaClusterRouter, HaClusterService, HaClusterSlave, Server
    from app.modules.service import installation
    second = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                           group_id=1, cred_id=11, haproxy=1, nginx=1)
    body = {'name': 'Target validation', 'description': 'Original description', 'vip': '192.0.2.90',
        'servers': [{'id': product.server.server_id, 'master': True, 'eth': 'eth0'},
                    {'id': second.server_id, 'master': False, 'eth': 'eth0'}],
        'services': {'haproxy': {'enabled': True, 'container_engine': 'native'},
                     'nginx': {'enabled': True}, 'apache': {'enabled': False}}, 'reconfigure': False}
    url = '/api/ha/cluster'
    if update:
        initial = product_client.post(url, json=body)
        assert initial.status_code == 201, initial.text
        url += f"/{initial.json['id']}"
        body['description'] = 'Should not save'
    body['reconfigure'] = True
    models = [HaCluster, HaClusterRouter, HaClusterSlave, HaClusterService, InstallationTasks]
    snapshot = lambda: [list(m.select().dicts()) for m in models]
    before = snapshot()
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    active = installation.active_haproxy_installations
    changed = []

    def replace_after_check(ids, *, locking=False):
        result = active(ids, locking=locking)
        if not locking and not changed:
            assert not Server._meta.database.in_transaction()
            Server.update(registration_key='c' * 32).where(Server.server_id == second.server_id).execute()
            changed.append(True)
        return result

    monkeypatch.setattr(installation, 'active_haproxy_installations', replace_after_check)
    response = product_client.open(url, method='PUT' if update else 'POST', json=body)
    assert response.status_code == 400 and 'registration changed' in response.json['error'], response.text
    assert changed and Server.get_by_id(second.server_id).registration_key == 'c' * 32
    assert snapshot() == before
