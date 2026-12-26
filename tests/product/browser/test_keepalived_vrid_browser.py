"""Manual/automatic VRIDs are usable through the real cluster and VIP dialogs."""
import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import HaClusterRouter, HaClusterVip, InstallationTasks
from tests.product.test_keepalived_vrid import members, cluster_body
from app.modules.service.haproxy_releases import Target


pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


@pytest.fixture
def cluster_page(logged_in, product_url, members, monkeypatch):
    # Replace external package/probe availability; keep forms and mutation APIs real.
    monkeypatch.setattr('app.modules.common.common.is_tool', lambda _name: True)
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target',
                        lambda _ip: (Target('debian', '13', 'trixie', 'x86_64', 'apt'), ['3.0.12']))
    page = logged_in
    page.route('**/api/service/**/status', lambda route: route.fulfill(
        json={'status': 'running', 'Version': '2.2.8'}))
    page.route('**/ha/cluster/*/status', lambda route: route.fulfill(json={'status': 'ok'}))
    page.route('**/server/show/if/**', lambda route: route.fulfill(body='eth0'))
    page.goto(product_url + '/ha/cluster')
    return page


def action(card, name):
    card.get_by_role('button', name='Actions', exact=False).click()
    card.get_by_role('menuitem', name=name, exact=True).click()


def test_create_cluster_with_manual_vrid_and_load_it_for_edit(cluster_page, tmp_path):
    page = cluster_page
    page.get_by_role('button', name='Create Keepalived cluster', exact=True).click()
    page.locator('#ha-cluster-name').fill('Manual-VRID')
    page.locator('#ha-cluster-desc').fill('Browser regression')
    page.locator('#ha-cluster-master-button').click()
    page.get_by_role('option', name='Product HAProxy', exact=True).click()
    page.locator('#ha-cluster-master-interface').fill('eth0')
    page.locator('#vrrp-ip').fill('192.0.2.100')
    page.locator('#add_check-33 .check-button').click()
    page.locator('#slave_int-33').fill('eth0')
    field = page.locator('#ha-cluster-vrid')
    expect(field).to_have_value('')
    field.fill('256')
    page.get_by_role('button', name='Next', exact=True).click()
    expect(page.locator('.toast-error')).to_contain_text('VRID must be an integer')
    expect(page.locator('#create-ha-cluster-step-1')).to_be_visible()
    field.fill('42')
    page.screenshot(path=str(tmp_path / 'cluster-vrid.png'), full_page=True)
    page.get_by_role('button', name='Next', exact=True).click()
    page.locator('label[for="virt_server"]').click()
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/api/ha/cluster')) as result:
        page.get_by_role('button', name='Save', exact=True).click()
    assert result.value.status == 201, result.value.text()
    cluster_id = result.value.json()['id']
    assert HaClusterRouter.get(HaClusterRouter.cluster_id == cluster_id).vrid == 42
    expect(page.locator('#create-ha-cluster-step-2')).to_be_hidden()
    card = page.locator(f'#cluster-{cluster_id}')
    action(card, 'Edit')
    expect(field).to_have_value('42')
    page.get_by_role('button', name='Cancel', exact=True).click()
    page.get_by_role('button', name='Create Keepalived cluster', exact=True).click()
    expect(field).to_have_value('')


def test_vip_manual_conflict_edit_and_automatic_selection(cluster_page, product_client, members):
    page = cluster_page
    response = product_client.post('/api/ha/cluster', json=dict(cluster_body(members), vrid=10))
    assert response.status_code == 201, response.text
    cluster_id = response.json['id']
    page.reload()
    card = page.locator(f'#cluster-{cluster_id}')
    action(card, 'Add VIP')
    dialog = page.locator('#add-vip')
    expect(dialog.locator('#master_int-11')).to_have_value('eth0')
    page.locator('#vrrp-ip-add').fill('192.0.2.101')
    field = page.locator('#vrrp-ip-add-vrid')
    expect(field).to_have_value('')
    field.fill('10')
    page.locator('label[for="vrrp-ip-add-virt_server"]').click()
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/vip')) as result:
        page.get_by_role('button', name='Save', exact=True).click()
    assert result.value.status == 409
    expect(page.locator('.toast-error')).to_contain_text('VRID 10 is already used')
    expect(dialog).to_be_visible()
    expect(field).to_have_value('10')
    field.fill('44')
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/vip')) as result:
        page.get_by_role('button', name='Save', exact=True).click()
    assert result.value.status == 201, result.value.text()
    vip_id = result.value.json()['id']
    assert HaClusterVip.get_by_id(vip_id).router_id.vrid == 44
    expect(dialog).to_be_hidden()
    card.locator(f'[data-vip-id="{vip_id}"]').click()
    expect(field).to_have_value('44')
    field.fill('')
    with page.expect_response(lambda r: r.request.method == 'PUT' and r.url.endswith(f'/vip/{vip_id}')) as result:
        page.get_by_role('button', name='Save', exact=True).click()
    assert result.value.status == 201, result.value.text()
    assert HaClusterVip.get_by_id(vip_id).router_id.vrid == 44
    action(card, 'Add VIP')
    expect(field).to_have_value('')
    expect(dialog.locator('#master_int-11')).to_have_value('eth0')
    page.locator('#vrrp-ip-add').fill('192.0.2.102')
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/vip')) as result:
        page.get_by_role('button', name='Save', exact=True).click()
    assert result.value.status == 201, result.value.text()
    assert HaClusterVip.get_by_id(result.value.json()['id']).router_id.vrid == 1


def test_failed_cluster_save_does_not_apply_configuration(cluster_page, product_client, members):
    page = cluster_page
    response = product_client.post('/api/ha/cluster', json=dict(cluster_body(members), vrid=10))
    cluster_id = response.json['id']
    response = product_client.post(f'/api/ha/cluster/{cluster_id}/vip', json=dict(
        vip='192.0.2.101', virt_server=False, servers=members, vrid=20))
    assert response.status_code == 201, response.text
    page.reload()
    action(page.locator(f'#cluster-{cluster_id}'), 'Edit')
    page.locator('#ha-cluster-vrid').fill('20')
    page.get_by_role('button', name='Next', exact=True).click()
    installs = []
    page.route('**/install/*', lambda route: (
        installs.append(route.request.url), route.fulfill(json={'task_id': 999})))
    with page.expect_response(lambda r: r.request.method == 'PUT' and r.url.endswith(f'/ha/cluster/{cluster_id}')) as result:
        page.get_by_role('button', name='Apply', exact=True).click()
    assert result.value.status == 409, result.value.text()
    expect(page.locator('#create-ha-cluster-step-2')).to_be_visible()
    expect(page.locator('.toast-error')).to_contain_text('VRID 20 is already used')
    assert not installs
    assert InstallationTasks.select().count() == 0


@pytest.mark.parametrize('width,theme', [(320, 'dark'), (390, 'light'), (1024, 'light')])
def test_keepalived_wizard_preserves_members_and_settings(cluster_page, width, theme):
    page = cluster_page
    page.set_viewport_size({'width': width, 'height': 640})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.reload()
    page.get_by_role('button', name='Create Keepalived cluster').click()
    dialog = page.locator('.ha-setup-dialog:visible')
    primary = page.locator('#ha-cluster-master-button')
    expect(page.locator('#ha-cluster-master')).to_have_value('')
    page.locator('#ha-cluster-name').fill('web-pair')
    primary.click()
    page.get_by_role('option', name='Product HAProxy', exact=True).click()
    expect(page.locator('#add_check-11')).to_be_hidden()
    page.locator('#ha-cluster-master-interface').fill('eth0')
    page.locator('#vrrp-ip').fill('192.0.2.100')
    page.locator('#add_check-33 .check-button').click()
    page.locator('#slave_int-33').fill('eth1')
    expect(page.locator('#ha-cluster-master option[data-id="33"]')).to_be_disabled()

    def check_layout():
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        assert dialog.locator('.ui-dialog-content').evaluate('el => el.scrollWidth <= el.clientWidth + 1')
        for action_button in dialog.locator('.ui-dialog-buttonpane button').all():
            expect(action_button).to_be_in_viewport(ratio=1)

    check_layout()
    page.get_by_role('button', name='Next', exact=True).click()
    expect(page.locator('#apache_cluster_engine-button')).to_be_hidden()
    page.locator('label[for="apache"]').click()
    page.locator('#apache_cluster_engine-button').click()
    page.get_by_role('option', name='Podman', exact=True).click()
    page.locator('label[for="syn_flood"]').click()
    check_layout()
    page.get_by_role('button', name='Back', exact=True).click()
    expect(page.locator('#slave_int-33')).to_have_value('eth1')
    expect(page.locator('#ha-cluster-master')).to_have_value('192.0.2.11')
    page.get_by_role('button', name='Next', exact=True).click()
    expect(page.locator('#apache_cluster_engine-button')).to_have_text('Podman')
    expect(page.locator('#syn_flood')).to_be_checked()
    page.get_by_role('button', name='Cancel', exact=True).click()
    page.get_by_role('button', name='Create Keepalived cluster').click()
    expect(page.locator('#ha-cluster-name')).to_have_value('')
    expect(page.locator('#apache')).not_to_be_checked()
    expect(page.locator('#syn_flood')).not_to_be_checked()
    expect(page.locator('#add_check-33')).to_be_visible()


def test_vip_mobile_reset_and_failed_member_load(cluster_page, product_client, members):
    page = cluster_page
    page.set_viewport_size(dict(width=320, height=640))
    cluster_id = product_client.post('/api/ha/cluster', json=cluster_body(members)).json['id']
    page.reload()
    card = page.locator(f'#cluster-{cluster_id}')
    action(card, 'Add VIP')
    dialog = page.locator('#add-vip')
    expect(dialog.locator('#master_int-11')).to_have_value('eth0')
    assert dialog.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    page.locator('label[for="vrrp-ip-add-virt_server"]').click()
    page.locator('#vrrp-ip-add').fill('192.0.2.222')
    page.get_by_role('button', name='Cancel', exact=True).click()
    page.route('**/ha/cluster/slaves/*', lambda route: route.fulfill(status=503, json={'error': 'Nodes unavailable'}))
    action(card, 'Add VIP')
    expect(dialog.locator('#vip-error')).to_contain_text('Nodes unavailable')
    expect(dialog.locator('#vip_servers input')).to_have_count(0)
    expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
    expect(dialog.locator('#vrrp-ip-add-virt_server')).to_be_checked()
    expect(dialog.locator('#vrrp-ip-add')).to_have_value('')
    page.get_by_role('button', name='Cancel', exact=True).click()
    page.unroute('**/ha/cluster/slaves/*')
    card.locator('[data-ha-action="edit-vip"]').click()
    expect(page.get_by_role('button', name='Save', exact=True)).to_be_enabled()
    expect(page.get_by_role('button', name='Delete', exact=True)).to_have_count(0)


def test_vip_change_and_confirmed_removal_refresh_focused_card(cluster_page, product_client, members):
    page = cluster_page
    cluster_id = product_client.post('/api/ha/cluster', json=cluster_body(members)).json['id']
    response = product_client.post(f'/api/ha/cluster/{cluster_id}/vip', json={
        'vip': '192.0.2.101', 'servers': members, 'virt_server': False,
    })
    vip_id = response.json['id']
    page.reload()
    vip = page.locator(f'[data-vip-id="{vip_id}"]')
    vip.click()
    page.locator('#vrrp-ip-add').fill('192.0.2.102')
    page.get_by_role('button', name='Save', exact=True).click()
    expect(vip).to_have_text('192.0.2.102')
    vip.click()
    editor = page.locator('.ui-dialog:has(#add-vip)')
    editor.get_by_role('button', name='Delete', exact=True).click()
    confirmation = page.get_by_role('dialog', name='Delete VIP 192.0.2.102?')
    confirmation.get_by_role('button', name='Cancel', exact=True).click()
    expect(editor).to_be_visible()
    editor.get_by_role('button', name='Delete', exact=True).click()
    confirmation.get_by_role('button', name='Delete', exact=True).click()
    expect(vip).to_have_count(0)
    assert not HaClusterVip.select().where(HaClusterVip.id == vip_id).exists()


def test_late_vip_response_does_not_overwrite_new_vip(cluster_page, product_client, members):
    page = cluster_page
    cluster_id = product_client.post('/api/ha/cluster', json=cluster_body(members)).json['id']
    page.reload()
    card = page.locator(f'#cluster-{cluster_id}')
    held = []
    endpoint = f'**/api/ha/cluster/{cluster_id}/vip/*'
    page.route(endpoint, lambda route: held.append(route))
    try:
        with page.expect_request(endpoint):
            card.locator('[data-ha-action="edit-vip"]').click()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        page.get_by_role('button', name='Cancel', exact=True).click()
        action(card, 'Add VIP')
        field = page.locator('#vrrp-ip-add')
        field.fill('192.0.2.202')
        with page.expect_response(endpoint):
            held.pop().continue_()
        page.wait_for_function('jQuery.active === 0')
        expect(field).to_have_value('192.0.2.202')
        expect(page.locator('#vrrp-ip-add-vrid')).to_have_value('')
        expect(page.locator('#vrrp-ip-add-virt_server')).to_be_checked()
    finally:
        for route in held:
            route.abort()
        page.unroute(endpoint)
