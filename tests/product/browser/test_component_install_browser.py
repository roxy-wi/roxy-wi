import json
import os
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import InstallationTasks, PacemakerCluster, Server
from app.modules.operations.queue import deserialize_operation_payload
from app.modules.service.haproxy_releases import Target

pytestmark = [pytest.mark.browser, pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
UBUNTU = Target('ubuntu', '26.04', 'resolute', 'aarch64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')


def choose_option(page, field, name):
    page.locator(f'#{field}-button').click()
    page.get_by_role('option', name=name, exact=True).click()


def choose_version(page, version):
    choose_option(page, 'hapver', version)


def select_host(page, name):
    choose_option(page, 'haproxyaddserv', name)


@pytest.mark.parametrize('width,theme', [(320, 'dark'), (390, 'light'), (768, 'light'), (1280, 'dark')])
def test_installer_tabs_fit_viewport(logged_in, product_url, monkeypatch, width, theme):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    page = logged_in
    page.set_viewport_size({'width': width, 'height': 820})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.goto(product_url + '/install#service')
    if theme == 'dark':
        expect(page.locator('#service .rw-panel')).to_have_css('background-color', 'rgb(31, 31, 31)')
    expect(page.locator('#haproxy-source-help')).to_be_hidden()
    expect(page.locator('#service [data-engine="podman"]:visible')).to_have_count(0)
    choose_option(page, 'nginx_container_engine', 'Podman')
    expect(page.locator('#service [data-engine="podman"]:visible')).to_have_count(1)
    expect(page.locator('#nginx_install')).to_be_disabled()
    for tab in ('service', 'monitoring', 'geolite2'):
        page.locator(f'#admin-tabs a[href="#{tab}"]').click()
        panel = page.locator('#' + tab)
        expect(panel).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        controls = panel.locator('.ui-selectmenu-button, .rw-button, .select2-selection, input')
        assert controls.evaluate_all("""items => items.every(item => {
            const rect = item.getBoundingClientRect();
            return !rect.width || (rect.left >= 0 && rect.right <= window.innerWidth);
        })""")
        if width <= 390:
            assert panel.locator('.install-fields').evaluate_all("""rows => rows.every(row =>
                getComputedStyle(row).gridTemplateColumns.split(' ').length === 1)""")


def test_monitoring_cluster_fields_and_metrics(logged_in, product_url, product, monkeypatch):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    PacemakerCluster.create(name='Pair', group_id=1, servers=json.dumps([{'server_id': product.server.server_id}]))
    Server.create(server_id=12, hostname='Not a member', ip='192.0.2.12', group_id='1', cred_id=11)
    page = logged_in
    page.set_viewport_size({'width': 320, 'height': 720})
    page.route('**/install/exporter/ha_cluster/version/*', lambda route: route.fulfill(body='1.4.3'))
    page.route('**/install/exporter/ha_cluster/status/*', lambda route: route.fulfill(json={'data': {
        'installed': True, 'version': '1.4.3', 'active': True, 'listen_address': '0.0.0.0', 'port': 9664,
        'metrics_available': True, 'samples': 1, 'pacemaker_available': True, 'corosync_available': True,
        'metrics': ['ha_cluster_pacemaker_node_status'],
    }}))
    page.goto(product_url + '/install#monitoring')
    expect(page.locator('#nodeexpver')).to_have_value('1.12.0')
    expect(page.locator('#node_exp_addserv option[value="192.0.2.12"]')).to_have_count(1)
    expect(page.locator('#ha_cluster_exp_addserv option[value="192.0.2.12"]')).to_have_count(0)
    expect(page.locator('#ha_cluster_exp_install')).to_be_disabled()
    choose_option(page, 'ha_cluster_exp_addserv', product.server.hostname)
    expect(page.locator('#cur_ha_cluster_exp_ver')).to_contain_text('1.4.3')
    expect(page.locator('#ha_cluster_exp_listen')).to_have_value(product.server.ip)
    expect(page.locator('#ha_cluster_exp_install')).to_be_enabled()
    expect(page.locator('#ha_cluster_exp_install')).to_have_text('Update')
    page.locator('#ha_cluster_exp_check').click()
    expect(page.locator('#ha_cluster_exp_status')).to_contain_text(f'{product.server.ip}:9664/metrics')
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_geoip_install_requires_current_server_and_service(logged_in, product_url, product, monkeypatch):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    page = logged_in
    pending = []
    page.route('**/install/geoip/haproxy/*', lambda route: pending.append(route))
    page.route('**/install/geoip/nginx/*', lambda route: route.fulfill(body='GeoLite2-Country.mmdb'))
    page.goto(product_url + '/install#geolite2')
    button = page.locator('#geoip_install')
    choose_option(page, 'geoipserv', product.server.hostname)
    expect(button).to_be_disabled()
    choose_option(page, 'geoip_service', 'HAProxy')
    expect(button).to_be_disabled()
    choose_option(page, 'geoip_service', 'NGINX')
    expect(page.locator('#cur_geoip')).to_have_text('Installed')
    with page.expect_response('**/install/geoip/haproxy/*'):
        pending.pop().fulfill(body='No such file or directory')
    page.wait_for_function('jQuery.active === 0')
    expect(button).to_be_disabled()
    expect(page.locator('#cur_geoip')).to_have_text('Installed')
    page.route('**/install/geoip/haproxy/*', lambda route: route.fulfill(body='No such file or directory'))
    choose_option(page, 'geoip_service', 'HAProxy')
    expect(button).to_be_enabled()
    expect(page.locator('#updating_geoip')).to_be_checked()
    page.locator('#updating_geoip').uncheck()
    page.route('**/install/geoip', lambda route: route.fulfill(json={'status': 'accepted', 'tasks_ids': []}))
    with page.expect_request('**/install/geoip') as submitted:
        button.click()
    assert submitted.value.post_data_json == {'server_ip': product.server.ip, 'service': 'haproxy', 'update': 0}


def test_installer_without_ansible_keeps_country_lookup(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: False)
    page = logged_in
    page.set_viewport_size({'width': 320, 'height': 720})
    page.goto(product_url + '/install#service')
    for tab in ('service', 'monitoring', 'geolite2'):
        page.locator(f'#admin-tabs a[href="#{tab}"]').click()
        expect(page.locator(f'#{tab} a[href$="#ansible"]')).to_be_visible()
        expect(page.locator(f'#{tab} .install-fields')).to_have_count(0)
    page.locator('#select2-geoip_select-container').click()
    page.locator('.select2-search__field').fill('Somalia')
    page.get_by_role('option', name='Somalia SO', exact=True).click()
    expect(page.locator('#geoip_select')).to_have_value('Somalia SO')
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


@pytest.mark.parametrize('service,button', [('haproxy','install'),('nginx','nginx_install'),('apache','apache_install')])
def test_existing_installation_form_queues_the_selected_podman_proxy(logged_in,product_url,product,monkeypatch,service,button):
    monkeypatch.setattr('app.modules.common.common.is_tool',lambda *_:True)
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target',
                        lambda *_: (DEBIAN, ['3.3.20']))
    page=logged_in
    page.route('**/service/'+service+'/192.0.2.11/status',lambda route:route.fulfill(json={'status':'failed'}))
    page.goto(product_url+'/install#service')
    page.locator('#'+service+'_container_engine-button').click()
    page.get_by_role('option',name='Podman',exact=True).click()
    expect(page.locator('#'+service+'_container_engine')).to_have_value('podman')
    page.locator('#'+service+'addserv-button').click()
    page.get_by_role('option',name='Product HAProxy',exact=True).click()
    expect(page.locator('#cur_'+service+'_ver')).to_contain_text('not installed')
    if service=='haproxy': choose_version(page, '3.3 (3.3.20)')
    if os.environ.get('ROXYWI_CAPTURE_CONTAINER_DOCS')=='1' and service=='haproxy':
        page.wait_for_load_state('networkidle')
        folder=Path(__file__).resolve().parents[3]/'.test-artifacts/managed-containers'
        folder.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=str(folder/'installation.png'))
    with page.expect_response('**/install/'+service+'/192.0.2.11') as response:
        page.locator('#'+button).click()
    assert response.value.status==202,response.value.text()
    task=InstallationTasks.get_by_id(response.value.json()['tasks_ids'][0])
    payload=deserialize_operation_payload(task.operation_payload)
    assert payload['ansible_role']=='podman_proxy'
    host=payload['inventory']['server']['hosts'][product.server.ip]
    assert host['service']==service and host['CONTAINER_ENGINE']=='podman'
    if service=='haproxy': assert host['IMAGE'].startswith('docker.io/haproxytech/haproxy-alpine:3.3.20@sha256:')
    assert host['CERT_DIR']=='/var/lib/roxy-wi/certificates/'+service
    assert payload['success_action']['request']['services'][service]['container_engine']=='podman'


@pytest.mark.parametrize('engine', ['Native', 'Docker', 'Podman'])
def test_witness_installation_uses_the_same_engine_selector(logged_in,product_url,product,engine):
    page=logged_in
    product.server.hostname='Product witness';product.server.save()
    page.goto(product_url+'/ha/cluster?setup=witness')
    page.locator('#pcmk-witness-engine-button').click()
    page.get_by_role('option',name=engine,exact=True).click()
    expect(page.locator('#pcmk-witness-engine')).to_have_value(engine.lower())
    page.locator('#pcmk-witness-server-button').click()
    page.get_by_role('option',name='Product witness',exact=False).click()
    if os.environ.get('ROXYWI_CAPTURE_CONTAINER_DOCS')=='1':
        page.wait_for_load_state('networkidle')
        folder=Path(__file__).resolve().parents[3]/'.test-artifacts/managed-containers'
        folder.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=str(folder/'witness.png'))
    page.locator('#pcmk-witness-install').click()
    with page.expect_response('**/pacemaker/api/witness/install') as response:
        page.get_by_role('button',name='Continue',exact=True).click()
    assert response.value.status==202,response.value.text()
    task=InstallationTasks.get_by_id(response.value.json()['task_id'])
    assert deserialize_operation_payload(task.operation_payload)['container_engine']==engine.lower()


@pytest.mark.parametrize('engine,configure_repo', [
    ('Native', False), ('Native', True), ('Docker', False), ('Podman', False),
])
def test_haproxy_34_lts_selection_reaches_the_installation_queue(
        logged_in, product_url, product, monkeypatch, engine, configure_repo):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    versions = ['3.0.12'] if configure_repo else ['3.4.10', '3.0.12']
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, versions))
    page = logged_in
    page.route('**/service/haproxy/192.0.2.11/status', lambda route: route.fulfill(json={'status': 'failed'}))
    page.goto(product_url + '/install#service')
    help_text = page.locator('#haproxy-source-help')
    expect(help_text).to_be_hidden()
    page.locator('#haproxy_container_engine-button').click()
    page.get_by_role('option', name=engine, exact=True).click()
    select_host(page, 'Product HAProxy')
    expect(page.locator('#cur_haproxy_ver')).to_contain_text('not installed')
    choose_version(page, '3.4' if engine == 'Native' else '3.4 (3.4.10)')
    repo = page.locator('#haproxy_apt_repository')
    expect(repo).not_to_be_checked()
    if configure_repo:
        expect(help_text).to_be_visible()
        expect(help_text).to_contain_text('trixie-backports-3.4')
        help_text.get_by_text('Configure HAProxy APT repository', exact=True).click()
        expect(repo).to_be_checked()
    else:
        expect(help_text).to_be_hidden()
    if engine == 'Native' and configure_repo and os.environ.get('ROXYWI_CAPTURE_CONTAINER_DOCS') == '1':
        page.wait_for_load_state('networkidle')
        folder = Path(__file__).resolve().parents[3] / 'docs/screenshots/managed-containers'
        page.screenshot(path=str(folder / 'haproxy-34.png'))
    with page.expect_response('**/install/haproxy/192.0.2.11') as response:
        page.locator('#install').click()
    assert response.value.status == 202, response.value.text()
    task = InstallationTasks.get_by_id(response.value.json()['tasks_ids'][0])
    payload = deserialize_operation_payload(task.operation_payload)
    host = payload['inventory']['server']['hosts'][product.server.ip]
    assert host['HAPVER'] == '3.4'
    assert host['HAPROXY_APT_REPOSITORY'] is configure_repo
    assert payload['ansible_role'] == ('podman_proxy' if engine == 'Podman' else 'haproxy')
    assert bool(host['DOCKER']) == (engine != 'Native')
    if engine == 'Podman':
        assert host['IMAGE'].startswith('docker.io/haproxytech/haproxy-alpine:3.4.10@sha256:')


@pytest.mark.parametrize('next_target', [ROCKY, UBUNTU], ids=['rocky', 'ubuntu'])
def test_haproxy_consent_does_not_follow_the_next_server(
        logged_in, product_url, product, monkeypatch, next_target):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    second = Server.create(server_id=12, hostname='Second managed server', ip='192.0.2.12',
                           group_id='1', cred_id=11, haproxy=1)
    target_versions = {product.server.ip: (DEBIAN, ['3.0.12']),
                       second.ip: (next_target, ['3.0.13'])}
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', target_versions.__getitem__)
    page = logged_in
    page.route('**/service/haproxy/*/status', lambda route: route.fulfill(json={'status': 'failed'}))
    page.goto(product_url + '/install#service')
    select_host(page, 'Product HAProxy')
    choose_version(page, '3.4')
    help_text = page.locator('#haproxy-source-help')
    repo = page.locator('#haproxy_apt_repository')
    help_text.get_by_text('Configure HAProxy APT repository', exact=True).click()
    expect(repo).to_be_checked()
    select_host(page, second.hostname)
    expect(repo).not_to_be_checked()
    if next_target == UBUNTU:
        choose_version(page, '3.4')
        expect(help_text).to_contain_text('resolute')
        expect(repo).not_to_be_checked()
        expect(page.locator('#install')).to_be_disabled()
    choose_version(page, '3.0')
    expect(help_text).to_be_hidden()
    with page.expect_response('**/install/haproxy/192.0.2.12') as response:
        page.locator('#install').click()
    assert response.value.status == 202, response.value.text()
    task = InstallationTasks.get_by_id(response.value.json()['tasks_ids'][0])
    host = deserialize_operation_payload(task.operation_payload)['inventory']['server']['hosts'][second.ip]
    assert host['HAPVER'] == '3.0'
    assert host['HAPROXY_TARGET']['distribution'] == next_target.distribution
    assert not host['HAPROXY_APT_REPOSITORY']
    assert not host['HAPROXY_SOURCE']


@pytest.mark.parametrize('old_status', [200, 404])
def test_installer_ignores_release_response_for_previous_host(
        logged_in, product_url, product, monkeypatch, old_status):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    second = Server.create(server_id=12, hostname='Second managed server', ip='192.0.2.12',
                           group_id='1', cred_id=11, haproxy=1)
    page = logged_in
    status_pending = []
    page.route('**/service/haproxy/192.0.2.11/status', lambda route: status_pending.append(route))
    current_status = {'status': 'failed'} if old_status == 200 else {'Version': '3.0.12'}
    expected_version = 'HAProxy is not installed' if old_status == 200 else '3.0.12'
    expected_button = 'Install' if old_status == 200 else 'Update'
    page.route('**/service/haproxy/192.0.2.12/status', lambda route: route.fulfill(json=current_status))
    stored = []
    page.route('**/install/haproxy/releases/11?*', lambda route: stored.append(route))
    page.route('**/install/haproxy/releases/12?*',
               lambda route: route.fulfill(json={'choices': [{'version': '2.8', 'availability': 'configured'}]}))
    page.goto(product_url + '/install#service')
    select_host(page, 'Product HAProxy')
    expect(page.locator('#install')).to_be_disabled()
    expect(page.locator('#cur_haproxy_ver')).to_have_text('')
    select_host(page, second.hostname)
    choose_version(page, '2.8')
    expect(page.locator('#cur_haproxy_ver')).to_have_text(expected_version)
    expect(page.locator('#install')).to_have_text(expected_button)
    assert len(stored) == len(status_pending) == 1
    with page.expect_response('**/service/haproxy/192.0.2.11/status'):
        status_pending[0].fulfill(status=old_status, json={'Version': '3.4.10'} if old_status == 200 else {})
    with page.expect_response('**/install/haproxy/releases/11?*'):
        stored[0].fulfill(json={'choices': [{'version': '3.4', 'availability': 'optional_source', 'source': 'older target'}]})
    expect(page.locator('#hapver')).to_have_value('2.8')
    expect(page.locator('#haproxy-source-help')).to_be_hidden()
    expect(page.locator('#cur_haproxy_ver')).to_have_text(expected_version)
    expect(page.locator('#install')).to_have_text(expected_button)


@pytest.mark.parametrize('valid_second', [True, False])
def test_native_cluster_wizard_queues_keepalived_and_haproxy(logged_in, product_url, product, monkeypatch, valid_second):
    from app.modules.db.db_model import HaCluster
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    second = Server.create(server_id=33, hostname='Secondary HAProxy', ip='192.0.2.33',
                           group_id=1, cred_id=11, haproxy=1, nginx=1)
    probed = []
    def inspect(ip):
        probed.append(ip)
        time.sleep(0.65)
        if ip == second.ip and not valid_second:
            return Target('unknown', '1', '', 'x86_64', ''), []
        return DEBIAN, ['3.0.12']
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    page = logged_in
    page.route('**/server/show/if/*', lambda route: route.fulfill(body='eth0'))
    page.route('**/service/keepalived/*/status', lambda route: route.fulfill(json={'status': 'failed'}))
    page.goto(product_url + '/ha/cluster')
    page.get_by_role('button', name='Create Keepalived cluster', exact=True).click()
    page.locator('#ha-cluster-name').fill('Native cluster')
    page.locator('#ha-cluster-desc').fill('Native selection regression')
    page.locator('#ha-cluster-master-button').click()
    page.get_by_role('option', name=product.server.hostname, exact=True).click()
    page.locator('#ha-cluster-master-interface').fill('eth0')
    page.locator('#vrrp-ip').fill('192.0.2.99')
    page.locator(f'#add_check-{second.server_id} .check-button').click()
    page.locator(f'#slave_int-{second.server_id}').fill('eth0')
    page.get_by_role('button', name='Next', exact=True).click()
    page.locator('label[for="hap"]').click()
    expect(page.locator('#haproxy_cluster_engine')).to_have_value('native')
    before = HaCluster.select().count(), InstallationTasks.select().count()
    page.evaluate("window.haTicks = 0; window.haTimer = setInterval(() => window.haTicks++, 50)")
    with page.expect_response(lambda r: r.url.endswith('/api/ha/cluster') and r.request.method == 'POST') as response:
        page.get_by_role('button', name='Apply', exact=True).click()
        expect(page.locator('#ha-cluster-save-progress')).to_be_visible(timeout=500)
        expect(page.get_by_role('button', name='Apply', exact=True)).to_be_disabled()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        page.keyboard.press('Escape')
        expect(page.locator('#create-ha-cluster-step-2')).to_be_visible()
        page.wait_for_function('window.haTicks >= 5')
    page.evaluate('clearInterval(window.haTimer)')
    if not valid_second:
        assert response.value.status == 400, response.value.text()
        expect(page.get_by_text('HAProxy release is not available on the selected server; refresh server information')).to_be_visible()
        expect(page.locator('#create-ha-cluster-step-2')).to_be_visible()
        expect(page.get_by_role('button', name='Apply', exact=True)).to_be_enabled()
        expect(page.locator('#hap')).to_be_checked()
        expect(page.locator('#ha-cluster-save-progress')).to_be_hidden()
        assert (HaCluster.select().count(), InstallationTasks.select().count()) == before
        assert probed == [product.server.ip, second.ip]
        return
    assert response.value.status == 201, response.value.text()
    expect(page.locator('#create-ha-cluster-step-2')).to_be_hidden()
    task_ids = response.value.json()['tasks_ids']
    assert len(task_ids) == 2
    tasks = [InstallationTasks.get_by_id(ident) for ident in task_ids]
    assert [t.service_name for t in tasks] == ['Keepalived', 'Haproxy']
    inv = deserialize_operation_payload(tasks[1].operation_payload)['inventory']
    assert set(inv['server']['hosts']) == {product.server.ip, second.ip}
    assert all(host['HAPVER'] == 'system' for host in inv['server']['hosts'].values())
    assert probed == [product.server.ip, second.ip]


@pytest.mark.parametrize('stale_consent', [False, True])
def test_pending_haproxy_submission_is_single_and_errors_are_shown_once(
        logged_in, product_url, product, monkeypatch, stale_consent):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    target = DEBIAN

    def inspect(_):
        time.sleep(0.65)
        return target, ['3.0.12']

    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    page = logged_in
    page.route('**/service/haproxy/192.0.2.11/status', lambda route: route.fulfill(json={'status': 'failed'}))
    page.goto(product_url + '/install#service')
    select_host(page, 'Product HAProxy')
    choose_version(page, '3.4')
    page.locator('#haproxy-source-help').get_by_text('Configure HAProxy APT repository', exact=True).click()
    before = InstallationTasks.select().count()
    requests = []
    page.on('request', lambda request: requests.append(request) if
            request.method == 'POST' and request.url.endswith('/install/haproxy/192.0.2.11') else None)
    if stale_consent:
        target = UBUNTU
    with page.expect_response('**/install/haproxy/192.0.2.11') as response:
        page.locator('#install').dblclick()
        expect(page.locator('#install')).to_be_disabled()
        # Even a state refresh or a direct handler invocation must not queue another job.
        page.evaluate("updateHaproxyInstallButton(); installService('haproxy')")
        expect(page.locator('#install')).to_be_disabled()
    expected = 400 if stale_consent else 202
    assert response.value.status == expected, response.value.text()
    if stale_consent:
        expect(page.locator('#install')).to_be_enabled()
    else:
        expect(page.locator('#install')).to_be_disabled()
    assert len(requests) == 1
    assert InstallationTasks.select().count() == before + (0 if stale_consent else 1)
    if stale_consent:
        expect(page.locator('#toast-container .toast-error')).to_have_count(1)
        # Re-evaluate the selection and retry after a transient submission failure.
        target = DEBIAN
        with page.expect_response('**/install/haproxy/192.0.2.11') as retry:
            page.locator('#install').click()
        assert retry.value.status == 202, retry.value.text()
        assert InstallationTasks.select().count() == before + 1


@pytest.mark.parametrize('terminal_status', ['completed', 'failed'])
def test_fast_accepted_haproxy_job_keeps_host_disabled_until_terminal(
        logged_in, product_url, product, monkeypatch, terminal_status):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', lambda *_: (DEBIAN, ['3.0.12']))
    second = Server.create(server_id=12, hostname='Second managed server', ip='192.0.2.12',
                           group_id='1', cred_id=11, haproxy=1)
    page = logged_in
    page.route('**/service/haproxy/*/status', lambda route: route.fulfill(json={'status': 'failed'}))
    page.goto(product_url + '/install#service')
    select_host(page, 'Product HAProxy')
    choose_version(page, '3.4')
    page.locator('#haproxy-source-help').get_by_text('Configure HAProxy APT repository', exact=True).click()
    requests = []
    page.on('request', lambda request: requests.append(request) if
            request.method == 'POST' and request.url.endswith('/install/haproxy/192.0.2.11') else None)
    with page.expect_response('**/install/haproxy/192.0.2.11') as response:
        page.locator('#install').click()
    assert response.value.status == 202, response.value.text()
    task_id = response.value.json()['tasks_ids'][0]
    # Ensure the first response and its AJAX completion callback have run
    # before the second click (not merely that the first POST is pending).
    page.wait_for_function("jQuery.active === 0")
    expect(page.locator('#install')).to_be_disabled()
    page.evaluate("$('#install').trigger('click'); updateHaproxyInstallButton(); installService('haproxy')")
    expect(page.locator('#install')).to_be_disabled()
    assert len(requests) == InstallationTasks.select().count() == 1
    select_host(page, second.hostname)
    choose_version(page, '3.0')
    expect(page.locator('#install')).to_be_enabled()
    select_host(page, 'Product HAProxy')
    choose_version(page, '3.4')
    page.locator('#haproxy-source-help').get_by_text('Configure HAProxy APT repository', exact=True).click()
    expect(page.locator('#install')).to_be_disabled()
    # A fresh page also discovers the queued task from the authorized catalog.
    page.reload()
    select_host(page, 'Product HAProxy')
    choose_version(page, '3.4')
    page.locator('#haproxy-source-help').get_by_text('Configure HAProxy APT repository', exact=True).click()
    expect(page.locator('#install')).to_be_disabled()
    InstallationTasks.update(status=terminal_status).where(InstallationTasks.id == task_id).execute()
    expect(page.locator('#install')).to_be_enabled(timeout=10000)
    with page.expect_response('**/install/haproxy/192.0.2.11') as retry:
        page.locator('#install').click()
    assert retry.value.status == 202, retry.value.text()
    assert InstallationTasks.select().count() == 2
