"""Stats operations share persistence, failure handling and configuration locks."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
import hashlib
from pathlib import Path
import threading

import pytest

from app.modules.db import add as add_sql
from app.modules.db.db_model import HaproxySection
from app.modules.service import haproxy_targets
from app.modules.service.stats import haproxy_stats_config as stats_config
from app.modules.service.stats import haproxy_stats_maxconn as maxconn
from tests.fixtures.haproxy_servers import server_host, maxconn_host  # noqa: F401
from tests.product.test_haproxy_stats_maxconn import body as maxconn_body
from tests.product.test_haproxy_stats_servers import prepare


def request(app, ip, operation, payload):
    with app.test_client() as client:
        login = client.post('/login', json={
            'login': 'admin', 'pass': 'TestBootstrapPassword!', 'next': '/admin',
        })
        assert login.status_code == 200
        client.environ_base['HTTP_X_CSRF_TOKEN'] = client.get_cookie('csrf_access_token').value
        client.environ_base['HTTP_ACCEPT'] = 'application/json'
        response = client.post(f'/stats/{operation}/haproxy/{ip}', json=payload)
        return response.status_code, response.json


def test_server_edit_and_maxconn_serialize_and_preserve_both_changes(
    app, product_client, product, server_host, monkeypatch,
):
    payload = prepare(product_client, product)
    validating, waiting, release = (threading.Event() for _ in range(3))
    original_lock = haproxy_targets.file_lock

    @contextmanager
    def observed_lock(path, **kwargs):
        if validating.is_set():
            waiting.set()
        with original_lock(path, **kwargs):
            yield

    def hold_first_validation(ip):
        if not validating.is_set():
            validating.set()
            assert release.wait(15), 'Concurrent request did not reach the lock'

    monkeypatch.setattr(haproxy_targets, 'file_lock', observed_lock)
    server_host.validation_hook = hold_first_validation
    with ThreadPoolExecutor(max_workers=2) as pool:
        edit = pool.submit(request, app, product.server.ip, 'servers', payload)
        try:
            assert validating.wait(15)
            maxconn = pool.submit(request, app, product.server.ip, 'maxconn', maxconn_body())
            assert waiting.wait(15)
            with pytest.raises(TimeoutError):
                maxconn.result(timeout=0.1)
            assert not server_host.writes and not server_host.saves
        finally:
            release.set()
        assert edit.result(timeout=15)[0] == 200
        status, result = maxconn.result(timeout=15)
        assert status == 200, result

    for node, record in zip((product.server, server_host.linked), server_host.records):
        assert 'server one 192.0.2.45:8181 check maxconn 150' in server_host.configs[node.ip]
        saved = HaproxySection.get_by_id(record.id).config['backend_servers'][0]
        assert (saved['server'], saved['port'], saved['maxconn']) == ('192.0.2.45', 8181, 150)
    assert len(server_host.saves) == 4


@pytest.mark.parametrize('operation', ['servers', 'maxconn'])
def test_topology_is_rechecked_after_waiting_for_existing_worker_lock(
    app, product_client, product, server_host, monkeypatch, operation,
):
    payload = prepare(product_client, product) if operation == 'servers' else maxconn_body()
    waiting = threading.Event()
    original_lock = haproxy_targets.file_lock
    # Use the pre-refactor lock path: old and new workers must still serialize.
    lock_dir = product.root / 'lib' / 'stats-maxconn-locks'
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / (hashlib.sha256(product.server.ip.encode()).hexdigest() + '.lock')

    @contextmanager
    def observed_lock(path, **kwargs):
        waiting.set()
        with original_lock(path, **kwargs):
            yield

    monkeypatch.setattr(haproxy_targets, 'file_lock', observed_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with original_lock(lock_path):
            future = pool.submit(request, app, product.server.ip, operation, payload)
            assert waiting.wait(15)
            server_host.linked.master = 0
            server_host.linked.save()
        status, result = future.result(timeout=15)
    assert status == 409 and result['code'] == 'target_changed'
    assert not server_host.validations and not server_host.writes and not server_host.saves


@pytest.mark.parametrize('operation,failure', [
    ('maxconn', 'runtime'), ('edit', 'runtime'),
    ('maxconn', 'save'), ('edit', 'save'), ('delete', 'save'),
    ('maxconn', 'database'), ('edit', 'database'), ('delete', 'database'),
])
def test_changes_stop_at_failed_stage_and_leave_other_nodes_pending(
    product_client, product, server_host, monkeypatch, operation, failure,
):
    payload = maxconn_body() if operation == 'maxconn' else prepare(product_client, product, operation)
    endpoint = 'maxconn' if operation == 'maxconn' else 'servers'
    prefix = 'maxconn' if operation == 'maxconn' else 'server'
    updates = []

    def update(*args, **kwargs):
        updates.append(args)
        raise RuntimeError('private-settings-detail')

    monkeypatch.setattr(add_sql, 'update_haproxy_section_maxconn', update)
    monkeypatch.setattr(add_sql, 'update_haproxy_server_settings', update)
    if failure != 'database':
        setattr(server_host, 'fail_' + failure, product.server.ip)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 502
    assert response.json['code'] == prefix + ('_section_sync_failed' if failure == 'database' else '_incomplete')
    first, second = response.json['nodes']
    assert first['runtime'] == ('unknown' if failure == 'runtime' or operation == 'delete' and failure == 'save' else 'applied')
    assert first['config'] == {'runtime': 'pending', 'save': 'unknown', 'database': 'saved'}[failure]
    assert second == dict(server=server_host.linked.ip, runtime='pending', config='pending',
                          **({'settings': 'pending'} if operation != 'maxconn' else {}))
    if operation != 'maxconn':
        assert first['settings'] == 'pending'
    assert len(server_host.writes) == (0 if operation == 'delete' else 1)
    assert len(server_host.saves) == len(updates) == (1 if failure == 'database' else 0)
    assert all(HaproxySection.get_by_id(record.id).config == record.config for record in server_host.records)
    assert 'private-' not in response.text


@pytest.mark.parametrize('operation', ['servers', 'maxconn'])
def test_failed_replica_download_cleans_all_candidates_before_any_write(
    product_client, product, server_host, monkeypatch, operation,
):
    payload = prepare(product_client, product) if operation == 'servers' else maxconn_body()
    download = stats_config.config.get_config
    candidates = []

    def fail_download(ip, filename, **kwargs):
        candidates.append(Path(filename))
        download(ip, filename, **kwargs)
        if ip == server_host.linked.ip:
            raise OSError('private-download-detail')

    monkeypatch.setattr(stats_config.config, 'get_config', fail_download)
    response = product_client.post(f'/stats/{operation}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 500
    assert len(candidates) == 2 and all(not path.exists() for path in candidates)
    assert not server_host.writes and not server_host.saves
    assert 'private-' not in response.text


def test_missing_runtime_reply_is_not_treated_as_confirmed_success(
    product_client, product, server_host, monkeypatch,
):
    commands = []

    def missing_reply(*args):
        commands.append(args)
        return None

    monkeypatch.setattr(maxconn, 'execute_runtime_command', missing_reply)
    response = product_client.post(f'/stats/maxconn/haproxy/{product.server.ip}', json=maxconn_body())
    assert response.status_code == 502
    assert response.json['code'] == 'maxconn_incomplete'
    assert response.json['nodes'] == [
        dict(server=product.server.ip, runtime='unknown', config='pending'),
        dict(server=server_host.linked.ip, runtime='pending', config='pending'),
    ]
    assert len(commands) == 1 and not server_host.saves
    assert all(HaproxySection.get_by_id(record.id).config == record.config for record in server_host.records)


def numeric_payload(client, product, operation, value=42):
    if operation == 'weight':
        return 'servers', prepare(client, product, 'weight', value)
    return 'maxconn', maxconn_body('server', value)


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
def test_numeric_change_stops_if_replica_detached_after_first_save(product_client, product, server_host, monkeypatch, operation):
    endpoint, payload = numeric_payload(product_client, product, operation)
    save = stats_config.config.upload_and_restart

    def detach(ip, *args, **kwargs):
        result = save(ip, *args, **kwargs)
        if ip == product.server.ip:
            server_host.linked.master = 0
            server_host.linked.save()
        return result

    monkeypatch.setattr(stats_config.config, 'upload_and_restart', detach)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 502, response.text
    assert response.json['nodes'][0]['config'] == 'saved'
    assert response.json['nodes'][1]['runtime'] == response.json['nodes'][1]['config'] == 'pending'
    assert [ip for ip, _command in server_host.writes] == [product.server.ip]
    assert [save[0] for save in server_host.saves] == [product.server.ip]


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
@pytest.mark.parametrize('field,value', [('server', '192.0.2.57'), ('port', 8081)])
def test_numeric_change_rejects_managed_endpoint_mismatch(product_client, product, server_host, operation, field, value):
    record = server_host.records[1]
    settings = record.config
    settings['backend_servers'][0][field] = value
    HaproxySection.update(config=settings).where(HaproxySection.id == record.id).execute()
    if operation == 'weight':
        from tests.product.test_haproxy_stats_servers import request_body
        response = product_client.get(f'/stats/servers/haproxy/{product.server.ip}', query_string=request_body('weight'))
    else:
        response = product_client.post(f'/stats/maxconn/haproxy/{product.server.ip}', json=maxconn_body())
    assert response.status_code == 409, response.text
    assert response.json['code'] == 'server_section_mismatch'
    assert not server_host.writes and not server_host.saves


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
def test_numeric_change_rejects_replaced_section_during_validation(product_client, product, server_host, operation):
    endpoint, payload = numeric_payload(product_client, product, operation)
    record = server_host.records[1]

    def replace(ip):
        if ip == server_host.linked.ip:
            HaproxySection.delete_by_id(record.id)
            HaproxySection.create(id=record.id + 100, server_id=record.server_id_id, type=record.type,
                name=record.name, config_path=record.config_path, file_id=record.file_id, config=record.config)

    server_host.validation_hook = replace
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 409, response.text
    assert not server_host.writes and not server_host.saves


def test_weight_confirmation_concurrent_duplicate_submissions(app, product_client, product, server_host):
    payload = prepare(product_client, product, 'weight', 42)
    barrier = threading.Barrier(2)

    def send():
        barrier.wait(timeout=15)
        return request(app, product.server.ip, 'servers', payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(status for status, _ in results) == [200, 409], results
    assert len(server_host.writes) == len(server_host.saves) == 2


def test_weight_confirmation_expiration(product_client, product, server_host):
    from app.modules.db.db_model import StatsConfigConfirmation
    payload = prepare(product_client, product, 'weight', 42)
    StatsConfigConfirmation.update(expires_at=0).execute()
    response = product_client.post(f'/stats/servers/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 409, response.text
    assert not server_host.writes and not server_host.saves


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
def test_numeric_change_works_without_managed_form(product_client, product, server_host, operation):
    HaproxySection.delete().execute()
    endpoint, payload = numeric_payload(product_client, product, operation)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 200, response.text
    assert HaproxySection.select().count() == 0
    assert len(server_host.writes) == len(server_host.saves) == 2


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
def test_numeric_change_rejects_managed_form_created_during_validation(product_client, product, server_host, operation):
    record = server_host.records[1]
    HaproxySection.delete_by_id(record.id)
    endpoint, payload = numeric_payload(product_client, product, operation)

    def create(ip):
        if ip == server_host.linked.ip:
            HaproxySection.create(server_id=record.server_id_id, type=record.type, name=record.name,
                config_path=record.config_path, file_id=record.file_id, config=record.config)

    server_host.validation_hook = create
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 409, response.text
    assert not server_host.writes and not server_host.saves


def test_weight_confirmation_migration_existing_database(product):
    import importlib
    from app.modules.db.db_model import StatsConfigConfirmation
    migration = importlib.import_module('app.modules.db.migrations.20261223010000_stats_config_confirmations')
    model = StatsConfigConfirmation
    model._meta.database.drop_tables([model])
    migration.up()
    migration.up()
    assert model.table_exists()
    assert {column.name for column in model._meta.database.get_columns(model._meta.table_name)} == {
        'token_hash', 'user_id', 'binding', 'revision', 'processes', 'expires_at'}
    migration.down()
    assert not model.table_exists()
    migration.up()


def test_weight_duplicate_confirmation_is_atomic_even_without_shared_file_lock(app, product_client, product, server_host, monkeypatch):
    payload = prepare(product_client, product, 'weight', 42)
    ready = threading.Barrier(2)
    consume = stats_config.consume_confirmation

    @contextmanager
    def separate_controller_lock(_nodes):
        # Emulate separate controller instances with non-shared lock paths but one DB.
        yield

    def concurrent(approval):
        ready.wait(timeout=15)
        return consume(approval)

    monkeypatch.setattr(stats_config, 'lock_servers', separate_controller_lock)
    monkeypatch.setattr(stats_config, 'consume_confirmation', concurrent)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(request, app, product.server.ip, 'servers', payload) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(status for status, _ in results) == [200, 409], results
    assert len(server_host.writes) == len(server_host.saves) == 2


def test_weight_confirmation_is_bound_to_operator(app, product_client, product, server_host):
    from app.modules.db.db_model import User, UserGroups
    from app.modules.roxy_wi_tools import Tools
    payload = prepare(product_client, product, 'weight', 42)
    user = User.create(username='weight-operator', email='weight-operator@example.test',
        password=Tools.get_hash('SyntheticWeightOperatorPassword!'), role_id='3', group_id='1',
        ldap_user=0, enabled=1)
    UserGroups.create(user_id=user.user_id, user_group_id=1, user_role_id=3)
    with app.test_client() as other:
        assert other.post('/login', json={'login': 'weight-operator', 'pass': 'SyntheticWeightOperatorPassword!'}).status_code == 200
        other.environ_base['HTTP_X_CSRF_TOKEN'] = other.get_cookie('csrf_access_token').value
        other.environ_base['HTTP_ACCEPT'] = 'application/json'
        response = other.post(f'/stats/servers/haproxy/{product.server.ip}', json=payload)
        assert response.status_code == 409, response.text
    assert not server_host.writes and not server_host.saves
    response = product_client.post(f'/stats/servers/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 200, response.text


def test_weight_detached_during_final_runtime_read_does_not_write_replica(
    product_client, product, server_host, monkeypatch,
):
    from app.modules.service.stats import haproxy_stats_servers as servers
    endpoint, payload = numeric_payload(product_client, product, 'weight')
    execute = servers.runtime.execute_runtime_command
    replica_reads = []

    def detach(ip, port, command):
        result = execute(ip, port, command)
        if ip == server_host.linked.ip and command.startswith('get weight ') and server_host.saves:
            replica_reads.append(command)
            if len(replica_reads) == 2:
                server_host.linked.master = 0
                server_host.linked.save()
        return result

    monkeypatch.setattr(servers.runtime, 'execute_runtime_command', detach)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert len(replica_reads) == 2
    assert response.status_code == 502, response.text
    assert response.json['nodes'][1] == dict(server=server_host.linked.ip, runtime='pending',
                                              config='pending', settings='pending')
    assert [ip for ip, _ in server_host.writes] == [product.server.ip]
    assert [save[0] for save in server_host.saves] == [product.server.ip]


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
@pytest.mark.parametrize('stage', ['runtime', 'file'])
@pytest.mark.parametrize('change', ['detach', 'registration', 'credential'])
def test_numeric_change_rechecks_replica_between_writes(
    product_client, product, server_host, monkeypatch, operation, stage, change,
):
    from app.modules.service.stats import haproxy_stats_servers as servers
    endpoint, payload = numeric_payload(product_client, product, operation)
    replica = server_host.linked
    record = server_host.records[1]

    def detach():
        from app.modules.db.db_model import Server
        if change == 'detach':
            Server.update(master=0).where(Server.server_id == replica.server_id).execute()
        elif change == 'registration':
            Server.update(registration_key='a' * 32).where(Server.server_id == replica.server_id).execute()
        else:
            Server.update(port=2223).where(Server.server_id == replica.server_id).execute()

    if stage == 'runtime':
        target = servers.runtime if operation == 'weight' else maxconn
        execute = target.execute_runtime_command

        def command(ip, port, text):
            result = execute(ip, port, text)
            if ip == replica.ip and text.startswith('set '):
                detach()
            return result
        monkeypatch.setattr(target, 'execute_runtime_command', command)
    else:
        save = stats_config.config.upload_and_restart

        def file_save(ip, *args, **kwargs):
            result = save(ip, *args, **kwargs)
            if ip == replica.ip:
                detach()
            return result
        monkeypatch.setattr(stats_config.config, 'upload_and_restart', file_save)

    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 502, response.text
    result = response.json['nodes'][1]
    assert result['runtime'] == 'applied'
    assert result['config'] == ('pending' if stage == 'runtime' else 'saved')
    if operation == 'weight':
        assert result['settings'] == 'pending'
    assert len(server_host.writes) == 2
    assert len(server_host.saves) == (1 if stage == 'runtime' else 2)
    assert HaproxySection.get_by_id(record.id).config == record.config


@pytest.mark.parametrize('drift', [None, 'hostname', 'port', 'runtime_port', 'runtime_address_during_validation'])
def test_maxconn_managed_dns_name_uses_declared_name_and_runtime_port(
    product_client, product, server_host, drift,
):
    for ip, record in zip(server_host.configs, server_host.records):
        server_host.configs[ip] = server_host.configs[ip].replace('192.0.2.30:8080', 'app1.example.org:8080')
        data = record.config
        data['backend_servers'][0]['server'] = 'app1.example.org'
        if ip == server_host.linked.ip and drift:
            if drift == 'runtime_port':
                row = next(row for row in server_host.rows[ip] if row['svname'] == 'one')
                row['addr'] = '192.0.2.30:8081'
            elif drift == 'runtime_address_during_validation':
                def change_address(target):
                    if target == server_host.linked.ip:
                        row = next(row for row in server_host.rows[target] if row['svname'] == 'one')
                        row['addr'] = '192.0.2.57:8080'
                server_host.validation_hook = change_address
            else:
                key, value = ('server', 'other.example.org') if drift == 'hostname' else ('port', 8081)
                data['backend_servers'][0][key] = value
        HaproxySection.update(config=data).where(HaproxySection.id == record.id).execute()
    response = product_client.post(f'/stats/maxconn/haproxy/{product.server.ip}', json=maxconn_body())
    assert response.status_code == (409 if drift else 200), response.text
    if drift:
        assert not server_host.writes and not server_host.saves
    else:
        assert len(server_host.writes) == len(server_host.saves) == 2
        for record in server_host.records:
            assert HaproxySection.get_by_id(record.id).config['backend_servers'][0]['maxconn'] == 150


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
@pytest.mark.parametrize('endpoint_value', ['192.0.2.57:8080', '192.0.2.30:8081'])
def test_numeric_change_rejects_manual_file_runtime_endpoint_drift(
    product_client, product, server_host, operation, endpoint_value,
):
    from tests.product.test_haproxy_stats_servers import request_body
    HaproxySection.delete().execute()
    ip = server_host.linked.ip
    server_host.configs[ip] = server_host.configs[ip].replace('192.0.2.30:8080', endpoint_value)
    response = (product_client.get(f'/stats/servers/haproxy/{product.server.ip}', query_string=request_body('weight'))
                if operation == 'weight' else
                product_client.post(f'/stats/maxconn/haproxy/{product.server.ip}', json=maxconn_body()))
    assert response.status_code == 409, response.text
    assert not server_host.writes and not server_host.saves
    assert HaproxySection.select().count() == 0


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
@pytest.mark.parametrize('original', ['absent', 'unchanged'])
def test_numeric_change_detects_section_race_even_without_planned_db_update(
    product_client, product, server_host, monkeypatch, operation, original,
):
    from copy import deepcopy
    record = server_host.records[1]
    unchanged = deepcopy(record.config)
    unchanged['backend_servers'][0][operation] = 42
    if original == 'absent':
        HaproxySection.delete_by_id(record.id)
    else:
        HaproxySection.update(config=unchanged).where(HaproxySection.id == record.id).execute()
    endpoint, payload = numeric_payload(product_client, product, operation)
    save = stats_config.config.upload_and_restart
    concurrent = deepcopy(unchanged)
    concurrent['backend_servers'][0][operation] = 77

    def change(ip, *args, **kwargs):
        result = save(ip, *args, **kwargs)
        if ip == server_host.linked.ip:
            if original == 'absent':
                HaproxySection.create(server_id=record.server_id_id, type=record.type, name=record.name,
                    config_path=record.config_path, file_id=record.file_id, config=concurrent)
            else:
                HaproxySection.update(config=concurrent).where(HaproxySection.id == record.id).execute()
        return result

    monkeypatch.setattr(stats_config.config, 'upload_and_restart', change)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == 502, response.text
    assert response.json['code'] == ('server' if operation == 'weight' else 'maxconn') + '_section_sync_failed'
    assert response.json['nodes'][1]['runtime'] == 'applied'
    assert response.json['nodes'][1]['config'] == 'saved'
    if operation == 'weight':
        assert response.json['nodes'][1]['settings'] == 'pending'
    assert HaproxySection.get(HaproxySection.server_id == record.server_id_id).config == concurrent
    assert len(server_host.writes) == len(server_host.saves) == 2


@pytest.mark.parametrize('operation', ['weight', 'maxconn'])
@pytest.mark.parametrize('race', ['none', 'replacement', 'deletion'])
def test_numeric_noop_requires_same_section_identity(product_client, product, server_host, monkeypatch, operation, race):
    from copy import deepcopy
    record = server_host.records[1]
    unchanged = deepcopy(record.config)
    unchanged['backend_servers'][0][operation] = 42
    HaproxySection.update(config=unchanged).where(HaproxySection.id == record.id).execute()
    endpoint, payload = numeric_payload(product_client, product, operation)
    save = stats_config.config.upload_and_restart

    def change(ip, *args, **kwargs):
        result = save(ip, *args, **kwargs)
        if ip == server_host.linked.ip and race != 'none':
            HaproxySection.delete_by_id(record.id)
            if race == 'replacement':
                HaproxySection.create(id=record.id + 100, server_id=record.server_id_id, type=record.type,
                    name=record.name, config_path=record.config_path, file_id=record.file_id, config=unchanged)
        return result

    monkeypatch.setattr(stats_config.config, 'upload_and_restart', change)
    response = product_client.post(f'/stats/{endpoint}/haproxy/{product.server.ip}', json=payload)
    assert response.status_code == (200 if race == 'none' else 502), response.text
    if race != 'none':
        assert response.json['code'] == ('server' if operation == 'weight' else 'maxconn') + '_section_sync_failed'
        assert response.json['nodes'][1]['config'] == 'saved'
        if operation == 'weight':
            assert response.json['nodes'][1]['settings'] == 'pending'
    assert len(server_host.saves) == 2
