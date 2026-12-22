"""Exercise the real authenticated Tools tab and its refresh behavior."""
import json
import os
from datetime import timedelta

import pytest
from playwright.sync_api import expect

from app.modules.common.time import utc_now
from app.modules.db.db_model import RoxyTool, WorkerState


pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium',
)]


@pytest.fixture()
def update_data(product, monkeypatch):
    monkeypatch.setenv('ROXYWI_DEPLOYMENT_MODE', 'compose')
    path = product.root / 'deployment-inventory.json'
    monkeypatch.setenv('ROXYWI_DEPLOYMENT_INVENTORY_FILE', str(path))
    now = utc_now()
    path.write_text(json.dumps({
        'schema':1, 'complete':True, 'observed_at':now.isoformat()+'Z',
        'services':[{'service':'roxy-wi-prometheus-exporter','version':'1.6','running':False}],
    }))
    WorkerState.create(worker_id='update-browser-metrics', service='metrics', instance_id='update-browser',
                       status='running', version='4.0.0', last_heartbeat=now,
                       expires_at=now+timedelta(minutes=5), group_ids=[1])
    for name, latest in [('roxy-wi-metrics','4.0.0'),('roxy-wi-prometheus-exporter','1.6')]:
        RoxyTool.update(current_version='1.0',new_version=latest).where(RoxyTool.name==name).execute()
    return path


@pytest.mark.parametrize('locale', ['en','ru','fr','es-ES','pt-br','zh'])
def test_tools_tab_uses_verified_versions_without_package_actions(logged_in, product_url, update_data, locale):
    page = logged_in
    page.context.add_cookies([{'name':'lang','value':locale,'url':product_url}])
    page.goto(product_url+'/admin#tools')
    metrics = page.locator('#roxy-wi-metrics')
    expect(metrics.locator('#current-version-roxy-wi-metrics')).to_have_text('4.0.0')
    exporter = page.locator('#roxy-wi-prometheus-exporter')
    expect(exporter.locator('#current-version-roxy-wi-prometheus-exporter')).to_have_text('1.6')
    expect(page.locator('#services_table [onclick^="updateService"]')).to_have_count(0)
    expect(page.locator('#admin-tabs a[href="#updatehapwi"], #updatehapwi')).to_have_count(0)
    expect(metrics.locator('.admin-version-cell').nth(1)).to_have_text('4.0.0')
    expect(page.locator('#current-version-roxy-wi-keep_alive')).to_have_count(0)
    expect(page.locator('.toast-error')).to_have_count(0)

    for width in (1366, 1024, 390, 320):
        page.set_viewport_size({'width': width, 'height': 820})
        # The sidebar collapses with a transition when crossing the mobile breakpoint.
        page.wait_for_function('document.documentElement.scrollWidth <= innerWidth')
        expect(metrics.locator('#current-version-roxy-wi-metrics')).to_be_visible()
        expect(exporter.locator('.admin-tool-management')).to_be_visible()
        if width <= 390:
            expect(page.locator('#roxy-wi-checker .admin-version-cell').first).to_be_hidden()
    metrics.scroll_into_view_if_needed()
    metrics.locator('.admin-actions-toggle').click()
    menu = metrics.get_by_role('menu')
    expect(menu).to_be_visible()
    bounds = menu.bounding_box()
    assert 0 <= bounds['x'] and bounds['x'] + bounds['width'] <= 320
    expect(menu.locator('[data-tool-action]')).to_have_count(3)
    page.keyboard.press('Escape')
    expect(menu).to_be_hidden()


def test_tools_filter_and_details_survive_refresh_and_retry(logged_in, product_url, update_data):
    page = logged_in
    page.set_viewport_size({'width': 390, 'height': 844})
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.goto(product_url + '/admin#tools')
    search = page.locator('#tool-filter')
    refresh = page.locator('#tools-refresh')
    toggle = page.locator('#roxy-wi-metrics .admin-tool-toggle')
    details = page.locator('#tool-details-roxy-wi-metrics')
    sections = page.locator('#services_table .admin-tools-section:visible')
    search.fill('  ROXY-WI-METR  ')
    expect(sections).to_have_text('Распределённые сервисы')
    expect(page.locator('#roxy-wi-checker')).to_be_hidden()
    toggle.press('Enter')
    expect(toggle).to_have_attribute('aria-expanded', 'true')
    expect(details).to_be_visible()
    expect(details.locator('code')).to_have_text('roxy-wi-metrics')
    expect(details.locator('time')).to_be_visible()
    search.fill('планировщик')
    expect(details).to_be_hidden()
    expect(page.locator('#roxy-wi-scheduler')).to_be_visible()
    search.fill('no-such-tool')
    expect(page.locator('#tools-empty')).to_be_visible()
    expect(sections).to_have_count(0)
    search.fill('metrics')
    expect(details).to_be_visible()
    expect(page.locator('#tools-empty')).to_be_hidden()

    page.route('**/admin/tools', lambda route: route.fulfill(status=503, body='unavailable'), times=1)
    refresh.click()
    expect(page.locator('#tools-status')).to_contain_text('Не удалось загрузить')
    expect(details).to_be_visible()
    expect(refresh).to_be_enabled()
    with page.expect_response('**/admin/tools') as retry:
        refresh.click()
    assert retry.value.ok
    expect(page.locator('#tools-status')).to_be_empty()
    expect(search).to_have_value('metrics')
    expect(sections).to_have_count(1)
    expect(details).to_be_visible()
    expect(toggle).to_have_attribute('aria-expanded', 'true')
    toggle.press('Space')
    expect(details).to_be_hidden()
    search.clear()
    expect(sections).to_have_count(3)


def test_refresh_expires_inventory_without_hiding_active_worker(logged_in, product_url, update_data):
    page = logged_in
    page.goto(product_url+'/admin#tools')
    expect(page.locator('#current-version-roxy-wi-prometheus-exporter')).to_have_text('1.6')
    exporter = page.locator('#roxy-wi-prometheus-exporter')
    expect(exporter.locator('.admin-tool-status-cell')).to_have_text('Stopped')
    expect(exporter.locator('.admin-tool-instances')).to_have_text('0')
    expect(page.locator('#roxy-wi-checker .admin-tool-status-cell')).to_have_text('Not detected')
    payload = json.loads(update_data.read_text())
    payload['observed_at'] = (utc_now()-timedelta(minutes=3)).isoformat()+'Z'
    update_data.write_text(json.dumps(payload))
    page.locator('#services_table .refresh').click()
    expect(page.locator('#current-version-roxy-wi-prometheus-exporter')).to_have_count(0)
    expect(exporter.locator('.admin-tool-status-cell')).to_have_text('No recent data')
    expect(exporter.locator('.admin-tool-instances')).to_be_empty()
    expect(page.locator('#current-version-roxy-wi-metrics')).to_have_text('4.0.0')
    expect(page.locator('.toast-error')).to_have_count(0)


def test_slow_refresh_cannot_restore_an_old_service_version(logged_in, product_url, update_data):
    page = logged_in
    page.goto(product_url + '/admin#tools')
    version = page.locator('#current-version-roxy-wi-prometheus-exporter')
    expect(version).to_have_text('1.6')
    pending = []
    page.route('**/admin/tools', lambda route: pending.append(route), times=1)
    with page.expect_request('**/admin/tools'):
        page.locator('#tools-refresh').click()
    expect(page.locator('#tools-refresh')).to_be_disabled()
    old_response = pending[0].fetch()
    payload = json.loads(update_data.read_text())
    payload['services'][0]['version'] = '1.7'
    update_data.write_text(json.dumps(payload))

    # Finishing an install also refreshes the list, even during a manual refresh.
    page.evaluate('loadServices()')
    expect(version).to_have_text('1.7')
    pending[0].fulfill(response=old_response)
    page.wait_for_function('jQuery.active === 0')
    expect(version).to_have_text('1.7')
    expect(page.locator('#tools-refresh')).to_be_enabled()


def test_local_service_confirmation_fits_mobile_and_can_be_cancelled(logged_in, product_url, monkeypatch):
    from app.modules.tools import common as tools

    monkeypatch.setenv('ROXYWI_DEPLOYMENT_MODE', 'package')
    monkeypatch.setattr(tools, 'update_cur_tool_versions', lambda: None)
    monkeypatch.setattr(tools, 'is_tool_active', lambda _: 'active')
    RoxyTool.update(current_version='1.6').where(RoxyTool.name == 'roxy-wi-prometheus-exporter').execute()
    page = logged_in
    page.set_viewport_size({'width': 320, 'height': 720})
    page.goto(product_url + '/admin#tools')
    page.locator('#tool-filter').fill('exporter')
    row = page.locator('#roxy-wi-prometheus-exporter')
    row.locator('.admin-actions-toggle').click()
    expect(row.locator('#start-roxy-wi-prometheus-exporter')).to_be_disabled()
    row.locator('#restart-roxy-wi-prometheus-exporter').click()
    dialog = page.locator('.ui-dialog:has(#dialog-confirm-services)')
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text('roxy-wi-prometheus-exporter')
    bounds = dialog.bounding_box()
    assert 0 <= bounds['x'] and bounds['x'] + bounds['width'] <= 320
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator('#tool-filter')).to_have_value('exporter')


@pytest.mark.parametrize('distribution,install_command', [
    ('ubuntu', ['sudo', 'apt-get', 'install', 'roxy-wi', '-y']),
    ('debian', ['sudo', 'apt-get', 'install', 'roxy-wi', '-y']),
    ('rocky', ['sudo', '-S', 'yum', '-y', 'install', 'roxy-wi']),
])
def test_package_upgrade_from_roxywi_row_uses_existing_updater(
        logged_in, product_url, monkeypatch, distribution, install_command):
    from app.modules.db import roxy as catalog
    from app.modules.tools import common as tools
    from app.version import get_service_version

    monkeypatch.setenv('ROXYWI_DEPLOYMENT_MODE', 'package')
    monkeypatch.setattr(tools, 'update_cur_tool_versions', lambda: None)
    monkeypatch.setattr(tools, 'is_tool_active', lambda _: 'inactive')
    monkeypatch.setattr(tools.distro, 'id', lambda: distribution)
    commands = []

    def upgrade(command):
        commands.append(command)
        return {'rc': 0, 'output': ['Unpacking roxy-wi'], 'error': ''}

    monkeypatch.setattr(tools.server_mod, 'subprocess_execute_with_rc', upgrade)
    monkeypatch.setattr(tools.server_mod, 'subprocess_execute', lambda _: (['99.0.0'], ''))
    catalog.update_app_versions(get_service_version(), '99.0.0')
    page = logged_in
    page.goto(product_url + '/admin#tools')
    row = page.locator('#roxy-wi')
    expect(row.locator('.admin-version-cell').first).to_have_text(get_service_version())
    expect(row.locator('.admin-version-cell').last).to_have_text('99.0.0')
    row.get_by_role('button', name='Actions').click()
    with page.expect_response('**/admin/tools/update/roxy-wi') as response:
        row.get_by_role('button', name='Update', exact=True).click()
    assert response.value.status == 200
    assert len(commands) == 1
    assert commands[0].split('&&')[-1].split() == install_command
    catalog.update_app_versions(get_service_version(), get_service_version())
    page.locator('#services_table .refresh').click()
    expect(row.locator('.admin-version-cell').last).to_have_text(get_service_version())
    row.get_by_role('button', name='Actions').click()
    expect(row.get_by_role('button', name='Update', exact=True)).to_have_count(0)


def test_unknown_component_versions_are_not_reported(logged_in, product_url, product, monkeypatch):
    monkeypatch.setenv('ROXYWI_DEPLOYMENT_MODE', 'compose')
    monkeypatch.setenv('ROXYWI_DEPLOYMENT_INVENTORY_FILE', str(product.root / 'missing.json'))
    page = logged_in
    page.set_viewport_size({'width': 1366, 'height': 820})
    page.goto(product_url + '/admin#tools')
    for name in ('fail2ban', 'rabbitmq-server'):
        row = page.locator('#' + name)
        expect(row.locator('.admin-tool-status-cell')).to_have_text('No recent data')
        expect(row.locator(f'#current-version-{name}')).to_have_count(0)
        cells = row.locator('.admin-version-cell')
        for index in range(2):
            cell = cells.nth(index)
            expect(cell).to_be_empty()
            expect(cell).to_be_visible()
            assert cell.evaluate("el => getComputedStyle(el, '::after').content") == '"—"'
        row.locator('.admin-tool-toggle').click()
        expect(page.locator('#tool-details-' + name)).to_contain_text(
            'The installed version could not be verified.'
        )
    page.set_viewport_size({'width': 390, 'height': 820})
    for name in ('fail2ban', 'rabbitmq-server'):
        for index in range(2):
            expect(page.locator('#' + name + ' .admin-version-cell').nth(index)).to_be_hidden()
