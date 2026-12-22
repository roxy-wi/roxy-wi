"""Verify the server list, shared editor and SSH confirmation with the real Flask routes."""
import os
from unittest.mock import Mock

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import Server, UserGroups
from tests.product.test_ssh_host_key_confirmation import ssh_peer


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


@pytest.fixture
def servers(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.modules.server.server.server_is_up', lambda ip, port: 'up')
    page = logged_in
    page.goto(product_url + '/admin#servers')
    expect(page.locator('#server_status-11')).to_have_class('rw-status-badge rw-status-running')
    return page


def submit(page):
    page.locator('.admin-server-dialog .ui-dialog-buttonpane button').first.click()


def test_status_refresh_preserves_draft_and_cancel_does_not_write(servers):
    page = servers
    page.locator('#hostname-11').click()
    expect(page.locator('#new-ip')).to_have_attribute('readonly', '')
    page.locator('#new-server-add').fill('pending-name')
    page.locator('#desc').fill('pending description')
    Server.update(hostname='renamed', enabled=0).where(Server.server_id == 11).execute()
    page.evaluate("serverIsUp('11')")
    expect(page.locator('#hostname-11')).to_have_text('renamed')
    expect(page.locator('#server-11 .server-disabled')).to_be_visible()
    expect(page.locator('#new-server-add')).to_have_value('pending-name')
    expect(page.locator('#desc')).to_have_value('pending description')
    expect(page.locator('#enable')).to_be_checked()
    page.keyboard.press('Escape')
    page.locator('#hostname-11').click()
    expect(page.locator('#new-server-add')).to_have_value('renamed')
    expect(page.locator('#desc')).to_have_value('Product fixture')
    expect(page.locator('#enable')).not_to_be_checked()


def test_save_fields_and_reopen_without_double_quoting(servers):
    page = servers
    row = page.locator('#server-11')
    row.locator('.admin-actions-toggle').click()
    row.locator('.admin-action-item.server-edit').click()
    page.locator('#new-server-add').fill('West proxy')
    page.locator('#desc').fill("Operator's proxy")
    for key in ('enable', 'firewall', 'protected'):
        page.locator(f'#server-add-table label[for="{key}"]').click()
    with page.expect_response('**/server/11') as response:
        submit(page)
    assert response.value.status == 201
    expect(page.locator('#server-add-table')).to_be_hidden()
    expect(row.locator('.server-hostname')).to_have_text('West proxy')
    expect(row.locator('.server-disabled')).to_be_visible()
    expect(row.locator('.server-protected')).to_be_visible()
    saved = Server.get_by_id(11)
    assert not saved.enabled and saved.firewall_enable and saved.protected
    assert (saved.group_id, saved.port, saved.ip, saved.cred_id) == ('1', 22, '192.0.2.11', 11)
    page.reload()
    page.locator('#hostname-11').click()
    expect(page.locator('#new-server-add')).to_have_value('West proxy')
    expect(page.locator('#desc')).to_have_value("Operator's proxy")
    expect(page.locator('#firewall')).to_be_checked()
    with page.expect_response('**/server/11'):
        submit(page)
    again = Server.get_by_id(11)
    assert (again.hostname, again.description) == (saved.hostname, saved.description)


def test_port_change_requires_confirmation_and_preserves_input_on_cancel(servers, ssh_peer):
    page = servers
    page.locator('#hostname-11').click()
    page.locator('#new-port').fill('2222')
    submit(page)
    review = page.locator('.ssh-host-key-dialog')
    expect(review).to_contain_text('2222')
    page.keyboard.press('Escape')
    expect(review).to_have_count(0)
    expect(page.locator('#new-port')).to_have_value('2222')
    assert Server.get_by_id(11).port == 22
    submit(page)
    expect(review).to_be_visible()
    review.locator('..').locator('.ui-dialog-buttonpane button').first.click()
    expect(page.locator('#server-add-table')).to_be_hidden()
    expect(page.locator('#server-11 .server-port')).to_have_text('2222')
    assert Server.get_by_id(11).ssh_host_key == ssh_peer.key


def test_copy_creates_an_independent_editable_row_and_resets_defaults(servers, ssh_peer):
    page = servers
    page.locator('#server-11 .admin-actions-toggle').click()
    page.locator('#clone-11').click()
    expect(page.locator('#new-ip')).to_be_empty()
    expect(page.locator('#new-server-add')).to_have_value('Product HAProxy')
    expect(page.locator('#credentials')).to_have_value('11')
    page.locator('#new-ip').fill('192.0.2.33')
    page.locator('#new-server-add').fill('copied-proxy')
    submit(page)
    page.locator('.ssh-host-key-dialog').locator('..').locator('.ui-dialog-buttonpane button').first.click()
    expect(page.locator('#server-add-table')).to_be_hidden()
    copy = Server.get(Server.ip == '192.0.2.33')
    assert copy.hostname == 'copied-proxy'
    assert Server.get_by_id(11).hostname == 'Product HAProxy'
    page.evaluate("""() => {
        document.execCommand = command => {
            if (command === 'copy') window.copiedAddress = document.activeElement.value;
            return true;
        };
    }""")
    page.locator(f'#ip-{copy.server_id}').click()
    assert page.evaluate('window.copiedAddress') == '192.0.2.33'
    page.locator(f'#hostname-{copy.server_id}').click()
    expect(page.locator('#new-ip')).to_have_value('192.0.2.33')
    page.keyboard.press('Escape')
    page.locator('#add-server-button').click()
    expect(page.locator('#new-server-add')).to_be_empty()
    expect(page.locator('#new-ip')).to_be_editable()
    expect(page.locator('#credentials')).to_have_value('')


def test_servers_search_and_group_credential_mismatch(servers):
    page = servers
    query = page.locator('#server-filter')
    for value in ('proxy', '192.0.2.11', 'DEFAULT'):
        query.fill(value)
        expect(page.locator('#server-11')).to_be_visible()
        expect(page.locator('#server-22')).to_be_hidden()
    query.fill('unmatched')
    expect(page.locator('#server-list-empty')).to_be_visible()
    query.clear()
    page.locator('#hostname-11').click()
    page.locator('#new-server-group-add-button').click()
    page.get_by_role('option', name='Other team', exact=True).click()
    expect(page.locator('#credentials')).to_have_value('')
    submit(page)
    expect(page.locator('#server-editor-error')).to_contain_text('SSH')
    assert Server.get_by_id(11).group_id == '1'


def test_group_admin_cannot_select_another_group(logged_in, product_url, product):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    page = logged_in
    page.goto(product_url + '/admin#servers')
    expect(page.locator('#server-22, #new-server-group-add')).to_have_count(0)
    page.locator('#hostname-11').click()
    page.locator('#new-server-add').fill('group-proxy')
    with page.expect_response('**/server/11') as saved:
        submit(page)
    assert saved.value.status == 201
    assert Server.get_by_id(11).group_id == '1'
    expect(page.locator('#hostname-11')).to_have_text('group-proxy')


def test_failed_read_cannot_open_an_empty_editor_and_write_can_be_retried(servers):
    page = servers
    page.route('**/server/11?*', lambda route: route.fulfill(status=503, json={}))
    page.locator('#hostname-11').click()
    expect(page.locator('.toast-message').filter(has_text='Could not load')).to_be_visible()
    expect(page.locator('#server-add-table')).to_be_hidden()
    page.unroute('**/server/11?*')
    page.locator('#hostname-11').click()
    page.locator('#new-server-add').fill('retry-name')
    page.route('**/server/11', lambda route: route.fulfill(status=503, json={'error': 'Retry later'}), times=1)
    submit(page)
    expect(page.locator('.toast-message').filter(has_text='Retry later')).to_be_visible()
    expect(page.locator('#new-server-add')).to_have_value('retry-name')
    submit(page)
    expect(page.locator('#hostname-11')).to_have_text('retry-name')


def test_slow_status_response_cannot_undo_a_successful_edit(servers):
    page = servers
    delayed = []
    page.route('**/server/check/server/11', lambda route: delayed.append(route), times=1)
    with page.expect_request('**/server/check/server/11'):
        page.evaluate("serverIsUp('11')")
    page.locator('#hostname-11').click()
    page.locator('#new-server-add').fill('current-name')
    with page.expect_response('**/server/check/server/11'):
        submit(page)
    with page.expect_response('**/server/check/server/11'):
        delayed[0].fulfill(json={
            'name': 'old-name', 'ip': '192.0.2.11', 'status': 'down', 'port': 22, 'group_id': 1,
        })
    page.wait_for_function('$.active === 0')
    expect(page.locator('#hostname-11')).to_have_text('current-name')
    expect(page.locator('#server_status-11')).to_have_text('Reachable')


def test_probe_failure_retains_the_row_until_server_is_removed(servers):
    page = servers
    page.locator('#server-filter').fill('192.0.2.11')
    page.route('**/server/check/server/11', lambda route: route.fulfill(status=503, json={}), times=1)
    page.evaluate("serverIsUp('11')")
    expect(page.locator('#server_status-11')).to_have_text('Unknown')
    expect(page.locator('#hostname-11')).to_be_visible()
    page.route('**/server/check/server/11', lambda route: route.fulfill(status=404, json={}), times=1)
    page.evaluate("serverIsUp('11')")
    expect(page.locator('#server-11')).to_have_count(0)
    expect(page.locator('#server-list-empty')).to_have_text('No servers match your search.')


def test_delete_confirmation_uses_the_selected_server(servers, monkeypatch):
    commands = Mock()
    monkeypatch.setattr('app.modules.server.server.subprocess', commands)
    page = servers
    row = page.locator('#server-11')
    dialog = page.locator('.ui-dialog').filter(has=page.locator('#dialog-confirm'))
    for confirm in (False, True):
        row.locator('.admin-actions-toggle').click()
        row.locator('.admin-action-item-danger').click()
        expect(dialog.locator('.ui-dialog-title')).to_contain_text('Product HAProxy')
        buttons = dialog.locator('.ui-dialog-buttonpane button')
        if not confirm:
            buttons.last.click()
            expect(row).to_be_visible()
            commands.run.assert_not_called()
            continue
        with page.expect_response('**/server/11') as response:
            buttons.first.click()
        assert response.value.status == 204
    expect(row).to_have_count(0)
    expect(page.locator('#server-22')).to_be_visible()
    commands.run.assert_called_once_with(['ssh-keygen', '-R', '192.0.2.11'], check=False)


@pytest.mark.parametrize('width,theme,locale', [(320, 'dark', 'ru'), (390, 'light', 'fr'), (1366, 'light', 'en')])
def test_server_actions_and_editor_fit_viewport(logged_in, product, product_url, width, theme, locale):
    Server.update(hostname='edge-' + 'x' * 95).where(Server.server_id == 11).execute()
    page = logged_in
    page.set_viewport_size({'width': width, 'height': 700})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.context.add_cookies([{'name': 'lang', 'value': locale, 'url': product_url}])
    page.goto(product_url + '/admin#servers')
    row = page.locator('#server-11')
    expect(row).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    expect(row.locator('.admin-actions-toggle')).to_be_in_viewport()
    row.locator('.admin-actions-toggle').click()
    row.locator('.admin-action-item.server-edit').click()
    dialog = page.locator('.admin-server-dialog')
    expect(dialog).to_be_visible()
    assert dialog.evaluate('el => el.scrollWidth <= el.clientWidth')
    expect(dialog.locator('.ui-dialog-buttonpane button').first).to_be_in_viewport()
    expect(dialog.locator('.ui-dialog-buttonpane button').last).to_be_in_viewport()
    assert page.locator('#new-server-add').evaluate(
        'el => getComputedStyle(el).color !== getComputedStyle(el).backgroundColor'
    )
    name = page.locator('#new-server-add')
    for field in ('new-server-group-add', 'credentials', 'slavefor'):
        button = page.locator(f'#{field}-button')
        expect(button).to_have_css('font-size', name.evaluate('el => getComputedStyle(el).fontSize'))
        assert button.evaluate("""button => {
            const rect = button.getBoundingClientRect();
            const text = button.querySelector('.ui-selectmenu-text').getBoundingClientRect();
            return Math.abs((rect.top + rect.bottom) - (text.top + text.bottom)) <= 2;
        }""")
        button.click()
        menu = page.locator(f'#{field}-menu')
        expect(menu).to_be_visible()
        page.keyboard.press('Escape')
        expect(menu).to_be_hidden()
        expect(dialog).to_be_visible()


@pytest.mark.parametrize('width', [320, 1366])
def test_long_primary_list_fits_and_keeps_keyboard_selection(logged_in, product_url, width):
    for number in range(12):
        Server.create(hostname=f'proxy-{number:02d}', ip=f'192.0.2.{number + 40}', group_id='1', cred_id=11)
    last = Server.create(hostname='z-' + 'x' * 95, ip='192.0.2.90', group_id='1', cred_id=11)
    page = logged_in
    page.set_viewport_size({'width': width, 'height': 650})
    page.goto(product_url + '/admin#servers')
    page.locator('#add-server-button').click()
    button = page.locator('#slavefor-button')
    menu = page.locator('#slavefor-menu')
    button.click()
    expect(menu).to_be_visible()
    bounds = menu.bounding_box()
    field = button.bounding_box()
    assert abs(bounds['width'] - field['width']) <= 1
    assert abs(bounds['x'] - field['x']) <= 1
    assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 650
    assert menu.evaluate('el => el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight')
    page.keyboard.press('End')
    page.keyboard.press('Enter')
    expect(page.locator('#slavefor')).to_have_value(str(last.server_id))
    expect(button).to_contain_text(last.hostname)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    button.click()
    expect(menu.locator('.ui-state-active')).to_be_in_viewport()
    page.keyboard.press('Escape')
    expect(page.locator('#server-add-table')).to_be_visible()
    expect(page.locator('#slavefor')).to_have_value(str(last.server_id))
