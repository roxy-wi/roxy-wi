"""Cluster cards own their operational dialogs and retain async state safely."""
import os
import re

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import ConfigChange, HaCluster, HaClusterService, HaMaintenancePlan, PacemakerCluster, Server
from tests.product.test_ha_readiness import readiness_cluster
from tests.product.test_ha_maintenance import maintenance_cluster, keepalived_maintenance, create, ka_create

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


def open_panel(page, provider, panel):
    card = page.locator(f'.ha-cluster-card[data-ha-provider="{provider}"]')
    card.get_by_role('button', name='Actions', exact=False).click()
    card.get_by_role('menuitem', name='HA readiness' if panel == 'readiness' else 'Node maintenance', exact=True).click()
    expect(page.locator(f'#ha-{panel}-dialog')).to_be_visible()


def close_panel(page):
    page.locator('.ha-cluster-dialog:visible .ui-dialog-titlebar-close').click()


@pytest.mark.parametrize('width', [390, 1090, 1440])
def test_cluster_card_width_matches_haproxy(
    logged_in, product_url, keepalived_maintenance, monkeypatch, width,
):
    """Compare both cluster providers with the two HAProxy cards at the same viewport."""
    monkeypatch.setattr('app.modules.server.server.subprocess_execute', lambda *_: (['0'], ''))
    page = logged_in
    page.set_viewport_size(dict(width=width, height=900))
    page.route('**/service/haproxy/statuses', lambda route: route.fulfill(json={'data': []}))
    page.route('**/service/haproxy/*/last-edit', lambda route: route.fulfill(body='—'))
    page.goto(product_url + '/service/haproxy')
    services = page.locator('.service-card-grid > .service-card')
    expect(services).to_have_count(2)
    service_width = services.first.bounding_box()['width']

    page.goto(product_url + '/ha/cluster')
    clusters = page.locator('.ha-cluster-card')
    expect(clusters).to_have_count(2)
    for card in clusters.all():
        assert card.bounding_box()['width'] == pytest.approx(service_width, abs=1)


@pytest.mark.parametrize('width,theme', [(1440, 'light'), (390, 'light'), (1440, 'dark')])
def test_common_cards_and_scoped_plan_history(
    logged_in, product_url, product_client, maintenance_cluster, keepalived_maintenance,
    width, theme, tmp_path,
):
    active = create(product_client, maintenance_cluster)
    terminal = ka_create(product_client, keepalived_maintenance)
    HaClusterService.create(cluster_id=keepalived_maintenance.cluster.id, service_id='1')
    ConfigChange.update(status='cancelled').where(ConfigChange.id == terminal.change_id).execute()
    page = logged_in
    page.set_viewport_size(dict(width=width, height=1000))
    page.route('**/api/service/haproxy/192.0.2.100/status', lambda route: route.fulfill(json={'status': 'running'}))
    page.goto(product_url + '/ha/cluster')
    expect(page.locator('.ha-cluster-card')).to_have_count(2)
    page.evaluate('(theme) => changeTheme(theme)', theme)
    pm = page.locator('[data-ha-provider="pacemaker"]')
    ka = page.locator('[data-ha-provider="keepalived"]')
    expect(pm.locator('.ha-plan-status')).to_contain_text('one · Draft')
    expect(ka.locator('.ha-plan-status')).to_be_hidden()
    expect(ka.locator('[data-ha-health]')).to_have_text('UP')
    expect(pm.locator('[data-ha-health]')).to_have_text('UP')
    expect(ka.locator('[data-ha-service="haproxy"]')).to_have_attribute('data-state', 'up')
    expect(page.locator('.ha-cluster-card .admin-actions-toggle svg')).to_have_count(2)
    for card in (pm, ka):
        expect(card.locator('.admin-action-item svg')).to_have_count(card.locator('.admin-action-item').count())
    assert page.locator('main').evaluate('(node) => node.scrollWidth <= node.clientWidth + 1')
    # Metadata polling must keep unchanged cards, focus and open menus in place.
    pm.evaluate('(node) => { window.originalClusterCard = node; }')
    pm.get_by_role('button', name='Actions', exact=False).click()
    with page.expect_response('**/ha/cluster/cards'):
        page.evaluate('RoxywiHAClusters.refresh()')
    assert pm.evaluate('(node) => node === window.originalClusterCard')
    expect(pm.get_by_role('menuitem', name='Node maintenance', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    page.wait_for_load_state('networkidle')
    page.screenshot(path=str(tmp_path / f'ha-clusters-{width}-{theme}.png'), full_page=True)
    pm.locator('.ha-plan-status').click()
    expect(page.locator(f'#maintenance-plans [data-plan="{active.id}"]')).to_be_visible()
    expect(page.locator('#maintenance-new')).to_be_hidden()
    close_panel(page)
    open_panel(page, 'keepalived', 'maintenance')
    expect(page.locator('#maintenance-plans [data-plan]')).to_have_count(0)
    expect(page.locator('#maintenance-new')).to_be_visible()
    page.locator('#ha-maintenance-tabs a[href="#ha-maintenance-history"]').click()
    expect(page.locator(f'#maintenance-history [data-plan="{terminal.id}"]')).to_be_visible()
    expect(page.locator('#maintenance-history')).not_to_contain_text('Maintain product node')
    assert page.locator('#ha-maintenance-dialog').evaluate('(node) => node.scrollWidth <= node.clientWidth + 1')
    page.screenshot(path=str(tmp_path / f'ha-history-{width}.png'), full_page=True)
    close_panel(page)
    # A reused cluster id must never retain the preceding registration's history.
    keepalived_maintenance.cluster.readiness_key = 'f' * 32
    keepalived_maintenance.cluster.save()
    open_panel(page, 'keepalived', 'maintenance')
    expect(page.locator('#maintenance-history [data-plan]')).to_have_count(0)
    close_panel(page)
    # Removing the last registrations must remove every stale card.
    HaCluster.delete().where(HaCluster.id == keepalived_maintenance.cluster.id).execute()
    PacemakerCluster.delete().where(PacemakerCluster.id == maintenance_cluster.cluster.id).execute()
    with page.expect_response('**/ha/cluster/cards'):
        page.evaluate('RoxywiHAClusters.refresh()')
    expect(page.locator('.ha-cluster-card')).to_have_count(0)
    expect(page.locator('#ha-clusters-empty')).to_be_visible()


def test_keepalived_live_status_clears_previous_health_and_recovers(
    logged_in, product_url, keepalived_maintenance, monkeypatch,
):
    page = logged_in
    page.goto(product_url + '/ha/cluster')
    card = page.locator('[data-ha-provider="keepalived"]')
    badge = card.locator('[data-ha-health]')
    expect(badge).to_have_text('UP')
    expect(badge).to_have_attribute('title', re.compile('one MASTER and ready standby'))

    owner = card.locator('[data-ha-owner]')
    expect(owner).to_contain_text(keepalived_maintenance.nodes[11]['name'])
    standby = keepalived_maintenance.nodes[33]
    standby['instances'][0]['state'] = 'FAULT'
    with page.expect_response('**/ha/cluster/*/status'):
        page.evaluate('RoxywiHAClusters.refresh()')
    expect(badge).to_have_text('Degraded')
    expect(badge).to_have_attribute('title', re.compile('a standby is not ready'))

    def unavailable(_cluster, _name, _server):
        raise RuntimeError('Private SSH detail')

    with monkeypatch.context() as patch:
        patch.setattr('app.modules.service.ha_readiness.keepalived_node', unavailable)
        with page.expect_response('**/ha/cluster/*/status'):
            page.evaluate('RoxywiHAClusters.refresh()')
        expect(badge).to_have_text('Unknown')
        expect(badge).to_have_attribute('title', re.compile('Not all members could be verified'))
        expect(owner).to_be_hidden()
        assert 'Private SSH detail' not in page.content()

    standby['instances'][0]['state'] = 'BACKUP'
    with page.expect_response('**/ha/cluster/*/status'):
        page.evaluate('RoxywiHAClusters.refresh()')
    expect(badge).to_have_text('UP')
    expect(badge).to_have_attribute('title', re.compile('one MASTER and ready standby'))


def test_live_status_failure_clears_previous_health_and_recovers(
    logged_in, product_url, maintenance_cluster, monkeypatch,
):
    from app.modules.pacemaker.remote import RemoteError

    maintenance_cluster.live['dc'] = 'one'
    page = logged_in
    page.goto(product_url + '/ha/cluster')
    card = page.locator('[data-ha-provider="pacemaker"]')
    badge = card.locator('[data-ha-health]')
    expect(badge).to_have_text('UP')
    expect(card.locator('[data-ha-node="one"] [data-ha-node-status]')).to_have_text('Online')
    expect(card.locator('[data-ha-quorum]')).to_have_text('Available')
    expect(card.locator('[data-ha-coordinator]')).to_have_text('one')
    expect(card.locator('[data-ha-resources]')).to_have_text('1 / 1 active')
    expect(card.locator('[data-ha-failures]')).to_have_text('0')
    assert 'div-server-head-up' in card.get_attribute('class')
    maintenance_cluster.live['quorate'] = False
    maintenance_cluster.live['nodes'][0]['standby'] = 'true'
    maintenance_cluster.live['nodes'][1]['online'] = 'false'
    maintenance_cluster.live['resources'][0].update(active='false', failed='true', blocked='true')
    maintenance_cluster.live['failures'] = 2
    with page.expect_response('**/pacemaker/api/*/status'):
        page.evaluate('RoxywiHAClusters.refresh()')
    expect(badge).to_have_text('No quorum')
    expect(card.locator('[data-ha-node="one"] [data-ha-node-status]')).to_have_text('Standby')
    expect(card.locator('[data-ha-node="two"] [data-ha-node-status]')).to_have_text('Offline')
    expect(card.locator('[data-ha-quorum]')).to_have_text('No quorum')
    expect(card.locator('[data-ha-resources]')).to_have_text('0 / 1 active · 1 failed / blocked')
    expect(card.locator('[data-ha-failures]')).to_have_text('2')
    assert 'div-server-head-down' in card.get_attribute('class')

    def unavailable(_cluster):
        raise RemoteError('Private SSH detail')

    with monkeypatch.context() as patch:
        patch.setattr('app.modules.pacemaker.service.status', unavailable)
        with page.expect_response('**/pacemaker/api/*/status') as response:
            page.evaluate('RoxywiHAClusters.refresh()')
        assert response.value.status == 502
        expect(badge).to_have_text('Unknown')
        expect(card.locator('[data-ha-node-status]')).to_have_text(['Unknown', 'Unknown'])
        expect(card.locator('[data-ha-quorum]')).to_have_text('Unknown')
        for field in ('coordinator', 'resources', 'failures'):
            expect(card.locator(f'[data-ha-{field}]')).to_have_text('—')
        assert 'div-server-head-dis' in card.get_attribute('class')
        assert 'Private SSH detail' not in page.content()
    maintenance_cluster.live['quorate'] = True
    maintenance_cluster.live['nodes'][0]['standby'] = 'false'
    maintenance_cluster.live['nodes'][0]['maintenance'] = 'true'
    maintenance_cluster.live['nodes'][1]['online'] = 'true'
    maintenance_cluster.live['resources'] = []
    maintenance_cluster.live['failures'] = 0
    maintenance_cluster.live['dc'] = '<img src=x onerror=alert(1)>'
    with page.expect_response('**/pacemaker/api/*/status'):
        page.evaluate('RoxywiHAClusters.refresh()')
    expect(badge).to_have_text('UP')
    expect(card.locator('[data-ha-node="one"] [data-ha-node-status]')).to_have_text('Maintenance')
    expect(card.locator('[data-ha-resources]')).to_have_text('0 / 0 active')
    expect(card.locator('[data-ha-coordinator]')).to_have_text('<img src=x onerror=alert(1)>')
    expect(card.locator('[data-ha-coordinator] img')).to_have_count(0)


def test_maintenance_inflight_create_survives_close_without_duplicates(
    logged_in, product_url, maintenance_cluster,
):
    page = logged_in
    page.goto(product_url + '/ha/cluster')
    open_panel(page, 'pacemaker', 'maintenance')
    page.locator('#maintenance-node-button').click()
    page.get_by_role('option', name='one', exact=True).click()
    page.locator('#maintenance-title').fill('OS')
    page.locator('#maintenance-capacity').fill('#7')
    page.locator('label[for="maintenance-confirm-capacity"]').click()
    held = []
    page.route('**/ha/api/maintenance', lambda route: held.append(route))
    try:
        page.get_by_role('button', name='Create maintenance plan', exact=True).click()
        expect(page.locator('#ha-maintenance-message')).to_contain_text('Creating')
        close_panel(page)
        open_panel(page, 'pacemaker', 'maintenance')
        expect(page.locator('#maintenance-capacity')).to_have_value('#7')
        page.locator('#ha-maintenance-create').dispatch_event('submit')
        assert len(held) == 1
        held.pop().continue_()
        expect(page.locator('#maintenance-plans [data-plan]')).to_have_count(1)
        assert HaMaintenancePlan.select().count() == 1
        close_panel(page)
        expect(page.locator('.ha-plan-status')).to_contain_text('Draft')
    finally:
        for route in held:
            route.abort()
        page.unroute('**/ha/api/maintenance')


@pytest.mark.parametrize('width', [320, 1280])
def test_keepalived_cluster_links_open_scoped_controls(
    logged_in, product_url, keepalived_maintenance, monkeypatch, width,
):
    """The cluster route renders the shared service cards and links to this registration."""
    monkeypatch.setattr('app.modules.server.server.subprocess_execute', lambda *_: (['0'], ''))
    Server.update(keepalived=1).where(Server.server_id.in_(list(keepalived_maintenance.nodes))).execute()
    monkeypatch.setattr('app.modules.service.keepalived.collect', lambda server: server)
    monkeypatch.setattr('app.modules.service.keepalived.summary',
                        lambda server: 'MASTER' if server.server_id == 11 else 'BACKUP')
    page = logged_in
    page.set_viewport_size(dict(width=width, height=800))
    page.route('**/service/keepalived/*/last-edit', lambda route: route.fulfill(body='—'))
    page.route('**/service/keepalived/statuses', lambda route: route.fulfill(json={'data': [
        {'server_id': ident, 'status': 'running'} for ident in keepalived_maintenance.nodes
    ]}))
    page.goto(product_url + '/ha/cluster')
    page.locator('[data-ha-provider="keepalived"] .server-name a').first.click()
    expect(page.locator('h2').first).to_contain_text(keepalived_maintenance.cluster.name)
    expect(page.locator('.ha-summary')).to_contain_text('192.0.2.100/24')
    expect(page.locator('#up-pannel [data-service-status="running"]')).to_have_count(2)
    expect(page.locator('#div-server-11')).to_contain_text('MASTER')
    expect(page.locator('#div-server-33')).to_contain_text('BACKUP')
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
    page.locator('[data-ha-panel="readiness"]').click()
    expect(page.locator('#ha-readiness-dialog')).to_be_visible()
    expect(page.locator('#ha-audit-cluster')).to_have_value(f'keepalived/{keepalived_maintenance.cluster.id}')
    expect(page.locator('#ha-readiness-check .rw-table-empty')).to_have_count(0)


def test_keepalived_management_only_opens_registered_cluster_in_group(product_client, keepalived_maintenance):
    cluster = keepalived_maintenance.cluster
    HaCluster.update(group_id=2).where(HaCluster.id == cluster.id).execute()
    assert product_client.get(f'/ha/cluster/{cluster.id}').status_code == 404


def test_unconfigured_cluster_does_not_fall_back_to_all_servers(product_client, product, monkeypatch):
    monkeypatch.setattr('app.modules.server.server.subprocess_execute', lambda *_: (['0'], ''))
    cluster = HaCluster.create(name='Incomplete registration', group_id=1, syn_flood=0, description='')
    response = product_client.get(f'/ha/cluster/{cluster.id}')
    assert response.status_code == 200
    assert 'No available servers' in response.text
    assert f'id="div-server-{product.server.server_id}"' not in response.text


def test_removed_members_do_not_keep_previous_health(logged_in, product_url, keepalived_maintenance):
    from app.modules.db.db_model import HaClusterSlave

    page = logged_in
    page.goto(product_url + '/ha/cluster')
    card = page.locator('[data-ha-provider="keepalived"]')
    badge = card.locator('[data-ha-health]')
    expect(badge).to_have_text('UP')
    held = []
    page.route('**/ha/cluster/*/status', lambda route: held.append(route))
    try:
        with page.expect_request('**/ha/cluster/*/status'):
            page.evaluate('RoxywiHAClusters.refresh()')
        HaClusterSlave.delete().where(HaClusterSlave.cluster_id == keepalived_maintenance.cluster.id).execute()
        with page.expect_response('**/ha/cluster/cards'):
            page.evaluate('RoxywiHAClusters.refresh()')
        expect(card.locator('.ha-card-member')).to_have_count(0)
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
        held.pop().fulfill(json={'status': 'ok', 'message': 'Old result', 'vips': []})
        page.wait_for_load_state('networkidle')
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
    finally:
        for route in held:
            route.abort()
        page.unroute('**/ha/cluster/*/status')


def test_changed_vip_does_not_inherit_pending_service_status(logged_in, product_url, keepalived_maintenance):
    from app.modules.db.db_model import HaClusterVip

    cluster = keepalived_maintenance.cluster
    HaClusterService.create(cluster_id=cluster.id, service_id='1')
    page = logged_in
    page.route('**/api/service/haproxy/192.0.2.100/status', lambda route: route.fulfill(json={'status': 'running'}))
    page.goto(product_url + '/ha/cluster')
    card = page.locator('[data-ha-provider="keepalived"]')
    badge = card.locator('[data-ha-service="haproxy"]')
    expect(badge).to_have_attribute('data-state', 'up')
    old, new = [], []
    page.unroute('**/api/service/haproxy/192.0.2.100/status')
    page.route('**/api/service/haproxy/192.0.2.100/status', lambda route: old.append(route))
    page.route('**/api/service/haproxy/192.0.2.101/status', lambda route: new.append(route))
    try:
        with page.expect_request('**/api/service/haproxy/192.0.2.100/status'):
            page.evaluate('RoxywiHAClusters.refresh()')
        HaClusterVip.update(vip='192.0.2.101/24').where(HaClusterVip.cluster_id == cluster.id).execute()
        with page.expect_response('**/ha/cluster/cards'):
            page.evaluate('RoxywiHAClusters.refresh()')
        expect(card).to_have_attribute('data-ha-vip', '192.0.2.101')
        expect(badge).to_have_attribute('data-state', 'unknown')
        assert len(new) == 1
        new.pop().fulfill(json={'status': 'failed'})
        expect(badge).to_have_attribute('data-state', 'down')
        old.pop().fulfill(json={'status': 'running'})
        page.wait_for_load_state('networkidle')
        expect(badge).to_have_attribute('data-state', 'down')
    finally:
        for route in old + new:
            route.abort()
        page.unroute('**/api/service/haproxy/*/status')


def test_reused_cluster_id_rejects_previous_registration_health(logged_in, product_url, keepalived_maintenance):
    cluster = keepalived_maintenance.cluster
    page = logged_in
    page.goto(product_url + '/ha/cluster')
    card = page.locator('[data-ha-provider="keepalived"]')
    badge = card.locator('[data-ha-health]')
    expect(badge).to_have_text('UP')
    held = []
    page.route('**/ha/cluster/*/status', lambda route: held.append(route))
    try:
        with page.expect_request('**/ha/cluster/*/status'):
            page.evaluate('RoxywiHAClusters.refresh()')
        HaCluster.update(readiness_key='f' * 32).where(HaCluster.id == cluster.id).execute()
        with page.expect_request('**/ha/cluster/*/status'):
            page.evaluate('RoxywiHAClusters.refresh()')
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
        assert len(held) == 2
        held.pop().fulfill(json={'status': 'error', 'message': 'New result', 'vips': []})
        expect(badge).to_have_text('DOWN')
        held.pop().fulfill(json={'status': 'ok', 'message': 'Old result', 'vips': []})
        page.wait_for_load_state('networkidle')
        expect(badge).to_have_text('DOWN')
    finally:
        for route in held:
            route.abort()
        page.unroute('**/ha/cluster/*/status')


@pytest.mark.parametrize('provider,change', [
    ('pacemaker', 'ip'), ('pacemaker', 'port'),
    ('keepalived', 'port'), ('keepalived', 'disabled'),
    ('keepalived', 'secondary-membership'),
])
def test_live_target_change_invalidates_held_cluster_health(
    logged_in, product_url, keepalived_maintenance, provider, change,
):
    from app.modules.db.db_model import HaClusterRouter, HaClusterSlave

    cluster = keepalived_maintenance.cluster
    if change == 'secondary-membership':
        router = HaClusterRouter.create(cluster_id=cluster.id, default=0)
        for server_id in (11, 33):
            HaClusterSlave.create(cluster_id=cluster.id, router_id=router.id, server_id=server_id)
    page = logged_in
    page.goto(product_url + '/ha/cluster')
    card = page.locator(f'[data-ha-provider="{provider}"]')
    badge = card.locator('[data-ha-health]')
    expect(badge).to_have_text('UP')
    revision = card.get_attribute('data-ha-status-revision')
    pattern = '**/pacemaker/api/*/status' if provider == 'pacemaker' else '**/ha/cluster/*/status'
    held = []

    def hold(route):
        held.append(route)

    def wait_for_held(count):
        # The request event may be delivered before the route callback.
        for _ in range(150):
            if len(held) >= count:
                break
            page.wait_for_timeout(20)
        assert len(held) == count

    page.route(pattern, hold)
    try:
        with page.expect_request(pattern):
            page.evaluate('RoxywiHAClusters.refresh()')
        wait_for_held(1)
        # Complete the old request server-side before changing its targets.
        previous = held[0].fetch()
        assert previous.ok
        if change == 'secondary-membership':
            HaClusterSlave.delete().where((HaClusterSlave.router_id == router.id) &
                                           (HaClusterSlave.server_id == 33)).execute()
        else:
            value = {'ip': {'ip': '192.0.2.77'}, 'port': {'port': 2222}, 'disabled': {'enabled': 0}}[change]
            Server.update(**value).where(Server.server_id == 33).execute()
        with page.expect_response('**/ha/cluster/cards'):
            page.evaluate('RoxywiHAClusters.refresh()')
        expect(card).not_to_have_attribute('data-ha-status-revision', revision, timeout=3000)
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
        wait_for_held(2)
        held.pop().fulfill(status=503, json={'message': 'New target unavailable'})
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
        held.pop().fulfill(response=previous)
        page.wait_for_load_state('networkidle')
        expect(badge).to_have_attribute('data-ha-health', 'unknown')
        assert not badge.text_content() == 'UP'
    finally:
        for route in held:
            route.abort()
        page.unroute(pattern)
