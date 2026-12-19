import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import InstallationTasks, Server
from app.modules.operations.queue import deserialize_operation_payload
from app.modules.service.haproxy_releases import Target

pytestmark = [pytest.mark.browser, pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
UBUNTU = Target('ubuntu', '26.04', 'resolute', 'aarch64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')


def choose_version(page, version):
    page.locator('#hapver-button').click()
    page.get_by_role('option', name=version, exact=True).click()


def select_host(page, name):
    page.locator('#haproxyaddserv-button').click()
    page.get_by_role('option', name=name, exact=True).click()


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
        folder=Path(__file__).resolve().parents[3]/'docs/screenshots/managed-containers'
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
        folder=Path(__file__).resolve().parents[3]/'docs/screenshots/managed-containers'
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


def test_installer_ignores_release_response_for_previous_host(
        logged_in, product_url, product, monkeypatch):
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda *_: True)
    second = Server.create(server_id=12, hostname='Second managed server', ip='192.0.2.12',
                           group_id='1', cred_id=11, haproxy=1)
    page = logged_in
    page.route('**/service/haproxy/*/status', lambda route: route.fulfill(json={'status': 'failed'}))
    stored = []
    page.route('**/install/haproxy/releases/11?*', lambda route: stored.append(route))
    page.route('**/install/haproxy/releases/12?*',
               lambda route: route.fulfill(json={'choices': [{'version': '2.8', 'availability': 'configured'}]}))
    page.goto(product_url + '/install#service')
    select_host(page, 'Product HAProxy')
    expect(page.locator('#install')).to_be_disabled()
    select_host(page, second.hostname)
    choose_version(page, '2.8')
    assert len(stored) == 1
    with page.expect_response('**/install/haproxy/releases/11?*'):
        stored[0].fulfill(json={'choices': [{'version': '3.4', 'availability': 'optional_source', 'source': 'older target'}]})
    expect(page.locator('#hapver')).to_have_value('2.8')
    expect(page.locator('#haproxy-source-help')).to_be_hidden()
