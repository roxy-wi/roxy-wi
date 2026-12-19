"""Install mode checks use only synthetic servers; never invoke Ansible."""
import pytest

from app.modules.db import service as service_sql
from app.modules.db.db_model import InstallationTasks, ServiceSetting
from app.modules.roxywi.class_models import HAClusterRequest, HAClusterService
from app.modules.roxywi.exception import RoxywiValidationError
from app.modules.service import installation
from app.views.ha.views import HAView

SETTINGS = '/service/settings/haproxy'
API = '/api/service/haproxy/11/install'


def select_ssh(client):
    result = client.post(SETTINGS, data={'serverSettingsSave': '11', 'serverSettingsDockerized': '0',
        'serverSettingsRestart': '0', 'stats_transport': 'ssh', 'stats_socket': '/run/haproxy/stats-read.sock'})
    assert result.status_code == 200


def forbidden(*args, **kwargs):
    pytest.fail('A rejected container transition must not perform this operation')


@pytest.mark.parametrize('engine, data', [
    ('docker', {'docker': True}), ('podman', {'container_engine': 'podman'}),
])
@pytest.mark.parametrize('method,url', [('PUT', API), ('POST', API), ('POST', '/install/haproxy/11')])
def test_install_endpoints_reject_container_transition_before_side_effects(
        product_client, monkeypatch, engine, data, method, url):
    select_ssh(product_client)
    before = [(r.setting, r.value) for r in ServiceSetting.select().order_by(ServiceSetting.setting)]
    tasks_before = InstallationTasks.select().count()
    monkeypatch.setattr(installation.service_sql, 'update_hapwi_server', forbidden)
    monkeypatch.setattr(installation, 'generate_haproxy_inv', forbidden)
    monkeypatch.setattr(installation, 'run_ansible_thread', forbidden)
    from app.views.install import views
    monkeypatch.setattr(views.service_command_sql, 'queue_checker_assignment', forbidden)
    monkeypatch.setattr(views.service_command_sql, 'queue_metrics_assignment', forbidden)

    response = product_client.open(url, method=method, json=data)
    assert response.status_code == 400, response.get_data(as_text=True)
    assert 'Select TCP for HAProxy Stats' in response.json['error']
    assert [(r.setting, r.value) for r in ServiceSetting.select().order_by(ServiceSetting.setting)] == before
    assert InstallationTasks.select().count() == tasks_before


@pytest.mark.parametrize('engine', ['docker', 'podman'])
def test_cluster_preflight_precedes_all_queues(product_client, product, monkeypatch, engine):
    select_ssh(product_client)
    monkeypatch.setattr(installation, 'install_service', forbidden)
    body = HAClusterRequest(name='synthetic-cluster', servers=[{'id': 11, 'master': True, 'eth': 'eth0'}],
                           services={'haproxy': HAClusterService(enabled=True, container_engine=engine)})
    with product_client.application.test_request_context(), pytest.raises(RoxywiValidationError, match='Select TCP'):
        from flask import g
        g.user_params = {'group_id': product.server.group_id, 'role': 1}
        HAView._install_service(body, 42)


@pytest.mark.parametrize('engine', ['docker', 'podman'])
def test_worker_rechecks_all_targets_before_remote_work(product_client, product, monkeypatch, engine):
    # A legitimate native node opted into SSH after the queue entry was created.
    select_ssh(product_client)
    task = InstallationTasks.create(service_name='Synthetic installation', server_ids=[11])
    monkeypatch.setattr(installation, 'run_ansible', forbidden)
    monkeypatch.setattr(installation, 'run_ansible_locally', forbidden)
    action = {'type': 'service-installed', 'service': 'haproxy',
              'server_ips': [product.server.ip],
              'request': {'services': {'haproxy': {'container_engine': engine}}}}
    role = 'podman_proxy' if engine == 'podman' else 'haproxy'
    installation.run_installations({}, [product.server.ip], role, task.id, forbidden, success_action=action)
    task = InstallationTasks.get_by_id(task.id)
    assert task.status == 'failed' and 'Select TCP for HAProxy Stats' in task.error
    assert service_sql.select_service_setting(11, 'haproxy', 'stats_transport') == 'ssh'
    assert service_sql.select_service_setting(11, 'haproxy', 'dockerized') == '0'


@pytest.mark.parametrize('engine', ['docker', 'podman'])
def test_post_install_checks_all_targets_before_persisting(product_client, product, monkeypatch, engine):
    select_ssh(product_client)
    monkeypatch.setattr(installation.service_sql, 'update_haproxy', forbidden)
    monkeypatch.setattr(installation.service_sql, 'insert_or_update_service_setting', forbidden)
    with pytest.raises(RoxywiValidationError, match='Select TCP'):
        installation.service_actions_after_install([product.other.ip, product.server.ip], 'haproxy',
            {'services': {'haproxy': {'container_engine': engine}}})


def test_api_can_save_container_mode_after_explicit_tcp_selection(product_client, monkeypatch):
    select_ssh(product_client)
    changed = product_client.post(SETTINGS, data={'serverSettingsSave': '11', 'serverSettingsDockerized': '0',
        'serverSettingsRestart': '0', 'stats_transport': 'tcp', 'stats_socket': '/run/haproxy/stats-read.sock'})
    assert changed.status_code == 200
    from app.views.install import views
    monkeypatch.setattr(views.service_command_sql, 'queue_checker_assignment', lambda *args: None)
    monkeypatch.setattr(views.service_command_sql, 'queue_metrics_assignment', lambda *args: None)
    assert product_client.put(API, json={'docker': True}).status_code == 201
    assert service_sql.select_service_setting(11, 'haproxy', 'dockerized') == '1'
    assert service_sql.select_service_setting(11, 'haproxy', 'stats_transport') == 'tcp'


def test_settings_cannot_switch_to_ssh_while_worker_owns_mode(product_client, product):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.modules.service import haproxy_install_mode

    locked, release = Event(), Event()

    def hold():
        with haproxy_install_mode.guard('haproxy', [product.server.server_id]):
            locked.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        worker = executor.submit(hold)
        try:
            assert locked.wait(5)
            response = product_client.post(SETTINGS, data={'serverSettingsSave': '11',
                'serverSettingsDockerized': '0', 'serverSettingsRestart': '0', 'stats_transport': 'ssh',
                'stats_socket': '/run/haproxy/stats-read.sock'})
            assert response.status_code == 409
            assert not ServiceSetting.select().exists()
        finally:
            release.set()
        worker.result()


def stored_settings():
    return dict((row.setting, row.value) for row in service_sql.select_service_settings(11, 'haproxy'))


def settings_seed(**values):
    for setting, value in values.items():
        assert service_sql.insert_or_update_service_setting(11, 'haproxy', setting, value)


@pytest.mark.parametrize('old,new', [('docker', 'podman'), ('podman', 'docker'), ('native', 'podman')])
def test_tools_api_switches_the_next_stats_snapshot_to_the_selected_runtime(
        product_client, product, monkeypatch, old, new):
    import json
    from app.modules.db.db_model import Setting
    from app.modules.service import managed_runtime
    from tests.fixtures.haproxy_stats import INFO, stats_csv

    stale_engine = 'docker' if old == 'native' else old
    settings_seed(dockerized='0' if old == 'native' else '1', container_engine=stale_engine,
                  container_name='same-name', container_owner='proxy-user',
                  container_unit='adopted-proxy.service' if old == 'podman' else '',
                  certificate_directory='/var/lib/roxy-wi/certificates/haproxy' if old == 'podman' else '',
                  stats_transport='tcp')
    Setting.update(value='1999').where(Setting.param == 'haproxy_sock_port', Setting.group_id == 1).execute()
    calls = []

    def fixture_reply(engine, command):
        calls.append((engine, command))
        assert command in ('show stat', 'show info')
        row = dict(pxname=f'{engine}-frontend', svname='FRONTEND', type=0, iid=2, sid=0, status='OPEN')
        return stats_csv([row]) if command == 'show stat' else INFO

    def remote_run(self, argv, *, data, timeout):
        binding = json.loads(data)
        assert argv[:2] == ['python3', '-c'] and timeout == 20
        assert binding['name'] == 'same-name'
        assert binding['payload']['server'] == '127.0.0.1' and binding['payload']['port'] == 1999
        return fixture_reply(binding['runtime']['engine'], binding['payload']['command'])

    def direct_tcp(server, port, command):
        assert (server, port) == (product.server.ip, 1999)
        return fixture_reply('native', command)

    monkeypatch.setattr(managed_runtime.Remote, 'run', remote_run)
    monkeypatch.setattr(managed_runtime.haproxy_runtime, 'execute_runtime_command', direct_tcp)
    url = f'/stats/view/haproxy/{product.server.ip}'

    def assert_snapshot(engine):
        calls.clear()
        response = product_client.get(url)
        assert response.status_code == 200, response.text
        assert response.json['rows'][0]['proxy'] == f'{engine}-frontend'
        assert calls == [(engine, cmd) for cmd in ('show info', 'show stat', 'show info')]

    assert_snapshot(old)
    changed = product_client.put(API, json={'container_engine': new, 'docker': False})
    assert changed.status_code == 201, changed.text
    settings = stored_settings()
    assert settings['dockerized'] == '1' and settings['stats_transport'] == 'tcp'
    assert settings['container_engine'] == new and settings['container_owner'] == 'root'
    assert settings['container_unit'] == settings['certificate_directory'] == ''
    assert_snapshot(new)


def test_api_keeps_compatible_same_engine_binding(product_client):
    binding = dict(dockerized='1', container_engine='podman', container_name='custom-proxy',
                   container_owner='proxy-user', container_unit='custom-proxy.service',
                   certificate_directory='/var/lib/roxy-wi/certificates/haproxy')
    settings_seed(**binding)
    response = product_client.put(API, json={'container_engine': 'podman'})
    assert response.status_code == 201, response.text
    assert stored_settings() == binding


def test_api_rejects_an_invalid_binding_without_settings_or_assignment_changes(product_client):
    from app.modules.db.db_model import ServiceAssignment, ServiceCommand

    settings_seed(dockerized='1', container_engine='docker', container_name='invalid name')
    before = stored_settings()
    counts = ServiceAssignment.select().count(), ServiceCommand.select().count()
    response = product_client.put(API, json={'container_engine': 'podman'})
    assert response.status_code == 400, response.text
    assert stored_settings() == before
    assert (ServiceAssignment.select().count(), ServiceCommand.select().count()) == counts


def test_api_rolls_back_binding_and_assignments_on_failed_write(product_client, monkeypatch):
    from app.modules.db.db_model import ServiceAssignment, ServiceCommand
    from app.views.install import views

    settings_seed(dockerized='1', container_engine='podman', container_owner='proxy-user',
                  container_unit='custom-proxy.service', stats_transport='tcp')
    before = stored_settings()
    counts = ServiceAssignment.select().count(), ServiceCommand.select().count()

    def fail(*args):
        assert stored_settings()['container_engine'] == 'docker'
        assert ServiceCommand.select().count() == counts[1] + 1
        raise RuntimeError('Synthetic metrics assignment failure')

    monkeypatch.setattr(views.service_command_sql, 'queue_metrics_assignment', fail)
    response = product_client.put(API, json={'container_engine': 'docker'})
    assert response.status_code == 500, response.text
    assert stored_settings() == before
    assert (ServiceAssignment.select().count(), ServiceCommand.select().count()) == counts


def test_api_does_not_queue_assignments_if_a_binding_write_fails(product_client, monkeypatch):
    from app.views.install import views

    original_save = service_sql.insert_or_update_service_setting

    def save(server_id, service, key, value):
        if key == 'container_engine':
            assert service_sql.select_service_setting(server_id, service, 'dockerized') == '1'
            return False
        return original_save(server_id, service, key, value)

    monkeypatch.setattr(service_sql, 'insert_or_update_service_setting', save)
    monkeypatch.setattr(views.service_command_sql, 'queue_checker_assignment', forbidden)
    monkeypatch.setattr(views.service_command_sql, 'queue_metrics_assignment', forbidden)
    response = product_client.put(API, json={'container_engine': 'podman'})
    assert response.status_code == 500, response.text
    assert stored_settings() == {}


def test_tools_operator_cannot_change_container_identity(product_client, product, monkeypatch):
    from app.modules.db.db_model import UserGroups
    from app.views.install import views

    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    settings_seed(dockerized='1', container_engine='docker')
    before = stored_settings()
    monkeypatch.setattr(views.service_command_sql, 'queue_checker_assignment', forbidden)
    monkeypatch.setattr(views.service_command_sql, 'queue_metrics_assignment', forbidden)

    response = product_client.put(API, json={'container_engine': 'podman'})
    assert response.status_code == 403, response.text
    assert stored_settings() == before


def test_api_return_to_native_removes_the_container_certificate_override(product_client):
    settings_seed(dockerized='1', container_engine='podman', stats_transport='tcp',
                  container_owner='proxy-user', container_unit='adopted-proxy.service',
                  certificate_directory='/var/lib/roxy-wi/certificates/haproxy')

    response = product_client.put(API, json={'container_engine': 'native', 'docker': True})
    assert response.status_code == 201, response.text
    settings = stored_settings()
    assert settings['dockerized'] == '0' and settings['stats_transport'] == 'tcp'
    assert settings['certificate_directory'] == ''
    assert settings['container_engine'] == 'podman' and settings['container_owner'] == 'proxy-user'
    assert settings['container_unit'] == 'adopted-proxy.service'


def test_stats_overview_pins_one_container_binding_for_the_whole_snapshot(
        product_client, product, monkeypatch):
    import json
    from app.modules.service import managed_runtime
    from tests.fixtures.haproxy_stats import INFO, stats_csv

    settings_seed(dockerized='1', container_engine='docker', container_name='same-name', stats_transport='tcp')
    calls = []

    def remote_run(self, argv, *, data, timeout):
        data = json.loads(data)
        engine, command = data['runtime']['engine'], data['payload']['command']
        if not calls:
            settings_seed(container_engine='podman')
        calls.append((engine, command))
        row = dict(pxname=f'{engine}-frontend', svname='FRONTEND', type=0, iid=2, sid=0, status='OPEN')
        return stats_csv([row]) if command == 'show stat' else INFO

    monkeypatch.setattr(managed_runtime.Remote, 'run', remote_run)
    url = f'/stats/view/haproxy/{product.server.ip}'
    for engine in ('docker', 'podman'):
        response = product_client.get(url)
        assert response.status_code == 200, response.text
        assert response.json['rows'][0]['proxy'] == f'{engine}-frontend'
        assert calls[-3:] == [(engine, cmd) for cmd in ('show info', 'show stat', 'show info')]
