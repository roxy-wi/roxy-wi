"""Exercise user administration in the real UI with isolated accounts."""
import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import User, UserGroups
from app.modules.roxy_wi_tools import Tools


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


@pytest.fixture
def operator(product):
    user = User.create(username='operator', email='operator@example.test', role_id='3',
                       group_id='1', enabled=1, ldap_user=0)
    UserGroups.create(user_id=user.user_id, user_group_id=1, user_role_id=3)
    return user.user_id


def confirm(page):
    page.locator('.admin-editor-dialog:visible .ui-dialog-buttonpane button').first.click()


def action(row, name):
    row.locator('.admin-actions-toggle').click()
    row.locator('button.admin-action-item.user-' + name).click()


def test_create_edit_filter_and_delete_user(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.modules.roxywi.user.alerting.send_email', lambda *_: None)
    page = logged_in
    page.goto(product_url + '/admin#users')
    page.locator('#user-filter').fill('new-operator')
    expect(page.locator('#users-empty')).to_be_visible()
    page.locator('#add-user-button').click()
    page.locator('#new-username').fill('new-operator')
    page.locator('#new-email').fill('operator@example.test')
    page.locator('#new-password').fill('SyntheticPassword123!')
    confirm(page)
    expect(page.locator('#user-add-table .admin-error')).to_be_visible()
    page.locator('#new-role-button').click()
    page.get_by_role('option', name='user', exact=True).click()
    page.locator('#new-group-button').click()
    page.get_by_role('option', name='Other team').click()
    with page.expect_response('**/user') as response:
        confirm(page)
    assert response.value.status == 201
    ident = response.value.json()['id']
    row = page.locator(f'#user-{ident}')
    expect(row.locator('.user-memberships')).to_have_text('Other team · user')
    expect(row.locator('.admin-actions-toggle svg')).to_have_count(1)
    expect(page.locator('#new-password')).to_have_value('')
    expect(page.locator('#user-filter')).to_have_value('')
    saved = User.get_by_id(ident)
    assert int(saved.group_id) == 2
    action(row, 'edit')
    expect(page.locator('#new-role-button')).to_be_hidden()
    expect(page.locator('#new-password')).to_be_hidden()
    page.locator('#new-username').fill('operator')
    page.locator('#new-email').fill('other@example.test')
    page.locator('label[for="activeuser"]').click()
    with page.expect_response(f'**/user/{ident}') as changed:
        confirm(page)
    assert changed.value.request.post_data_json == {
        'username': 'operator', 'email': 'other@example.test', 'enabled': 0,
    }
    expect(row.locator('.rw-status-stale')).to_be_visible()
    assert User.get_by_id(ident).password == saved.password
    page.reload()
    expect(row.locator('.user-login')).to_have_text('operator')
    expect(row.locator('.rw-status-stale')).to_be_visible()
    page.locator('#user-filter').fill('  OTHER@Example  ')
    expect(page.locator('#ajax-users tbody tr:visible')).to_have_count(1)
    action(row, 'delete')
    confirm(page)
    expect(row).to_have_count(0)
    expect(page.locator('#users-empty')).to_be_visible()
    assert User.get_or_none(User.user_id == ident) is None


def test_group_admin_changes_only_the_active_group_role(logged_in, product_url, product, operator):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    UserGroups.create(user_id=operator, user_group_id=2, user_role_id=2)
    page = logged_in
    page.goto(product_url + '/admin#users')
    row = page.locator(f'#user-{operator}')
    expect(row.locator('.user-edit, .user-delete, .user-password, .user-services')).to_have_count(0)
    expect(page.locator('#new-role option[value="1"], #new-group')).to_have_count(0)
    expect(row.locator('.user-memberships')).to_have_text('user')
    action(row, 'roles')
    page.locator('#user-role-button').click()
    page.get_by_role('option', name='guest', exact=True).click()
    confirm(page)
    expect(row.locator('.user-memberships')).to_have_text('guest')
    page.reload()
    expect(row.locator('.user-memberships')).to_have_text('guest')
    other = UserGroups.get((UserGroups.user_id == operator) & (UserGroups.user_group_id == 2))
    assert other.user_role_id == 2
    UserGroups.update(user_role_id=1).where(
        (UserGroups.user_id == operator) & (UserGroups.user_group_id == 2)
    ).execute()
    page.reload()
    expect(row.locator('button.admin-action-item')).to_have_count(0)
    expect(row.locator('a.admin-action-item')).to_have_attribute('href', f'/history/user/{operator}')


def test_user_access_dialogs_after_server_services(logged_in, product_url, operator):
    page = logged_in
    page.goto(product_url + '/admin#servers')
    server = page.locator('#server-11')
    server.locator('.admin-actions-toggle').click()
    server.get_by_role('button', name='Manage services', exact=True).click()
    expect(page.locator('#checked_services')).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#admin-tabs a[href="#users"]').click()
    row = page.locator(f'#user-{operator}')
    action(row, 'services')
    expect(page.locator('#checked_services')).to_have_count(1)
    page.locator('#remove_service-1 button').click()
    expect(page.locator('#add_service-1 button')).to_be_focused()
    page.keyboard.press('Escape')
    action(row, 'roles')
    page.locator('#remove_group-1 button').click()
    expect(page.locator('#add_group-1 button')).to_be_focused()
    page.keyboard.press('Escape')
    action(row, 'roles')
    page.locator('#remove_group-1 button').click()
    confirm(page)
    expect(page.locator('#user-groups-form .admin-error')).to_be_visible()
    page.locator('#add_group-2 button').click()
    expect(page.locator('#add_role-2')).to_have_value('4')
    page.locator('#add_role-2-button').click()
    page.get_by_role('option', name='user', exact=True).click()
    confirm(page)
    expect(row.locator('.user-memberships')).to_have_text('Other team · user')
    page.reload()
    expect(row.locator('.user-memberships')).to_have_text('Other team · user')


def test_failed_access_load_cannot_overwrite_saved_services(logged_in, product_url, operator):
    page = logged_in
    page.goto(product_url + '/admin#users')
    row = page.locator(f'#user-{operator}')
    page.route(f'**/user/services/{operator}', lambda route: route.fulfill(status=503), times=1)
    action(row, 'services')
    expect(page.locator('#change-user-service-dialog .admin-error')).to_be_visible()
    expect(page.locator('.admin-editor-dialog:visible .ui-dialog-buttonpane button').first).to_be_disabled()
    page.keyboard.press('Escape')
    action(row, 'services')
    expect(page.locator('#checked_services #remove_service-1')).to_be_visible()
    page.locator('#remove_service-1 button').click()
    page.route(f'**/user/services/{operator}', lambda route: route.fulfill(json={'status': 'failed'}), times=1)
    confirm(page)
    expect(page.locator('#change-user-service-dialog .admin-error')).to_be_visible()
    expect(page.locator('#add_service-1')).to_be_visible()
    assert '1' in User.get_by_id(operator).user_services.split()


def test_failed_updates_keep_input_and_password_is_cleared_on_close(logged_in, product_url, operator):
    page = logged_in
    page.goto(product_url + '/admin#users')
    row = page.locator(f'#user-{operator}')
    row.locator('.user-login').click()
    page.locator('#new-username').fill('renamed')
    page.route(f'**/user/{operator}', lambda route: route.fulfill(status=503), times=1)
    confirm(page)
    expect(page.locator('#user-add-table .admin-error')).to_be_visible()
    expect(page.locator('#new-username')).to_have_value('renamed')
    page.keyboard.press('Escape')
    expect(row.locator('.user-login')).to_have_text('operator')
    action(row, 'password')
    page.locator('#user-password').fill('NewSecretFixture123!')
    page.locator('#user-password-confirm').fill('mismatch')
    confirm(page)
    expect(page.locator('#user-password-form .admin-error')).to_be_visible()
    page.keyboard.press('Escape')
    expect(page.locator('#user-password')).to_have_value('')
    action(row, 'password')
    page.locator('#user-password').fill('NewSecretFixture123!')
    page.locator('#user-password-confirm').fill('NewSecretFixture123!')
    confirm(page)
    expect(page.locator('#user-password-form')).to_be_hidden()
    assert Tools.check_password('NewSecretFixture123!', User.get_by_id(operator).password)[0]


def test_ldap_lookup_and_create_do_not_submit_a_local_password(logged_in, product_url, monkeypatch):
    monkeypatch.setenv('ROXYWI_LDAP_ENABLE', '1')
    monkeypatch.setattr('app.modules.roxywi.user.alerting.send_email', lambda *_: None)
    monkeypatch.setattr('app.modules.roxywi.user.get_ldap_email', lambda _: '["directory@example.test","example.test"]')
    page = logged_in
    page.goto(product_url + '/admin#users')
    page.locator('#add-user-button').click()
    page.locator('#new-username').fill('directory')
    page.locator('#search_ldap_user').click()
    expect(page.locator('#new-username')).to_have_value('directory@example.test')
    expect(page.locator('#new-password')).to_be_hidden()
    page.locator('#new-role-button').click()
    page.get_by_role('option', name='guest', exact=True).click()
    with page.expect_response('**/user') as response:
        confirm(page)
    assert 'password' not in response.value.request.post_data_json
    assert response.value.status == 201
    ident = response.value.json()['id']
    user = User.get_by_id(ident)
    assert user.ldap_user and not user.password
    assert int(user.role_id) == 4
    row = page.locator(f'#user-{ident}')
    expect(row.locator('.user-password')).to_have_count(0)
    row.locator('.user-login').click()
    expect(page.locator('#new-username')).not_to_be_editable()
    expect(page.locator('#new-email')).not_to_be_editable()
    page.keyboard.press('Escape')
    page.locator('#add-user-button').click()
    expect(page.locator('#new-password')).to_be_editable()
    expect(page.locator('#new-username')).to_have_value('')


@pytest.mark.parametrize('width', [320, 390, 1021])
def test_user_dialogs_fit_narrow_viewports(logged_in, product_url, operator, width):
    page = logged_in
    page.set_viewport_size({'width': width, 'height': 605})
    page.goto(product_url + '/admin#users')
    if width <= 390:
        page.wait_for_function('window.scrollY === 0')
        menu = page.locator('#app-mobile-nav-toggle').bounding_box()
        assert page.locator('#user-filter').bounding_box()['y'] >= menu['y'] + menu['height']
    row = page.locator(f'#user-{operator}')
    for name in ['add', 'roles', 'services', 'password', 'delete']:
        if name == 'add':
            page.locator('#add-user-button').click()
        else:
            action(row, name)
        if name == 'roles':
            expect(page.locator('#remove_group-1')).to_be_visible()
        if name == 'services':
            expect(page.locator('#checked_services')).to_be_visible()
        dialog = page.locator('.admin-editor-dialog:visible')
        expect(dialog).to_be_visible()
        if name == 'add':
            login = page.locator('#new-username').bounding_box()
            assert login['height'] == (36 if width <= 620 else 30)
            assert page.locator('#new-password').bounding_box()['height'] == login['height']
            for field in ('#new-email', '#new-group-button', '#new-role-button'):
                control = page.locator(field).bounding_box()
                assert control['height'] == login['height']
                assert abs(control['width'] - login['width']) <= 1
        bounds = dialog.bounding_box()
        assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
        assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 606
        assert dialog.locator('.user-form').evaluate('el => el.scrollWidth <= el.clientWidth')
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
