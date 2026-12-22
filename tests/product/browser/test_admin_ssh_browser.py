"""Exercise the SSH credential list and dialogs with isolated product data."""
import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import Cred, UserGroups
from app.modules.server.ssh import decrypt_password


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


def confirm(page):
    page.locator('.admin-ssh-dialog:visible .ui-dialog-buttonpane button').first.click()


def open_action(page, cred_id, action):
    row = page.locator(f'#ssh-table-{cred_id}')
    row.locator('.admin-actions-toggle').click()
    row.locator('.ssh-' + action).last.click()


def test_rename_preserves_password_and_uses_same_id_after_reload(logged_in, product_url):
    page = logged_in
    previous = Cred.get_by_id(11).password
    name = "O'Brien <edge>"
    page.goto(product_url + '/admin#ssh')
    page.locator('#ssh-table-11 .ssh-name').click()
    expect(page.locator('#ssh_pass')).to_have_value('')
    page.locator('#new-ssh-add').fill(name)
    page.locator('#ssh_user').fill('deploy')
    with page.expect_response('**/server/cred/11') as saved:
        confirm(page)
    assert saved.value.status == 201
    assert 'password' not in saved.value.request.post_data_json
    assert Cred.get_by_id(11).password == previous
    expect(page.locator('#ssh-table-11 .ssh-name')).to_have_text(name)
    expect(page.locator('#credentials option[value="11"]')).to_have_text(name)
    page.reload()
    expect(page.locator('#ssh-table-11 .ssh-name')).to_have_text(name)
    open_action(page, 11, 'edit')
    expect(page.locator('#new-ssh-add')).to_have_value(name)
    page.locator('#ssh_pass').fill('synthetic-replacement')
    confirm(page)
    expect(page.locator('#ssh-add-table')).to_be_hidden()
    assert decrypt_password(Cred.get_by_id(11).password) == 'synthetic-replacement'
    expect(page.locator('#ssh_pass')).to_have_value('')


def test_same_name_in_two_groups_and_key_upload_target(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin#ssh')
    page.locator('#add-ssh-button').click()
    page.locator('#new-ssh-add').fill('Product SSH')
    page.locator('#ssh_user').fill('backup')
    page.locator('#new-sshgroup-button').click()
    page.get_by_role('option', name='Other team').click()
    with page.expect_response('**/server/cred') as created:
        confirm(page)
    cred_id = created.value.json()['id']
    expect(page.locator('#ssh_enable_table tbody tr')).to_have_count(2)
    expect(page.locator(f'#ssh-table-{cred_id} .admin-actions-toggle svg')).to_have_count(1)
    assert Cred.get_by_id(cred_id).group_id == 2
    expect(page.locator(f'#credentials option[value="{cred_id}"]')).to_have_text('Product SSH')
    page.locator('#ssh-filter').fill('  OTHER teAm ')
    expect(page.locator('#ssh-table-11')).to_be_hidden()
    open_action(page, cred_id, 'upload')
    expect(page.locator('#ssh-key-form .ssh-target')).to_contain_text('backup · Other team')
    key = page.locator('#ssh_cert')
    phrase = page.locator('#ssh-key-pass')
    key.fill('synthetic-upload-fixture!')
    phrase.fill('synthetic-phrase')
    with page.expect_response(f'**/server/cred/{cred_id}') as uploaded:
        confirm(page)
    assert uploaded.value.request.method == 'PATCH'
    assert uploaded.value.status == 201
    expect(page.locator('#ssh-key-form')).to_be_hidden()
    expect(key).to_have_value('')
    expect(phrase).to_have_value('')
    assert not Cred.get_by_id(11).private_key
    assert Cred.get_by_id(cred_id).private_key
    open_action(page, cred_id, 'edit')
    page.locator('#new-ssh_enable-button').click()
    page.get_by_role('option', name='Password', exact=True).click()
    page.locator('#ssh_pass').fill('synthetic-switch')
    confirm(page)
    expect(page.locator(f'#credentials option[value="{cred_id}"]')).to_have_text('Product SSH')
    expect(page.locator('#ssh-filter')).to_have_value('  OTHER teAm ')
    open_action(page, cred_id, 'delete')
    confirm(page)
    expect(page.locator(f'#ssh-table-{cred_id}')).to_have_count(0)
    expect(page.locator(f'#credentials option[value="{cred_id}"]')).to_have_count(0)
    expect(page.locator('#ssh-empty')).to_be_visible()
    page.locator('#ssh-filter').clear()
    expect(page.locator('#ssh-table-11')).to_be_visible()


def test_group_admin_cannot_modify_shared_credentials_from_another_group(logged_in, product_url, product):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    Cred.create(id=23, name='Shared', username='backup', group_id=2, key_enabled=1, shared=1)
    Cred.create(id=24, name='Hidden', username='deploy', group_id=2, key_enabled=1, shared=0)
    page = logged_in
    page.goto(product_url + '/admin#ssh')
    expect(page.locator('#ssh-table-24, #ssh-table-23 button, select#new-sshgroup')).to_have_count(0)
    expect(page.locator('#ssh-table-23 .admin-actions-empty')).to_have_text('Read only')
    page.locator('#ssh-table-11 .ssh-name').click()
    page.locator('#new-ssh-add').fill('ops')
    confirm(page)
    expect(page.locator('#ssh-table-11 .ssh-name')).to_have_text('ops')
    assert Cred.get_by_id(11).group_id == 1


def test_failed_upload_and_in_use_deletion_keep_the_row(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin#ssh')
    open_action(page, 11, 'upload')
    page.route('**/server/cred/11', lambda route: route.fulfill(status=503, body='unavailable'), times=1)
    page.locator('#ssh_cert').fill('synthetic-key')
    page.locator('#ssh-key-pass').fill('synthetic-phrase')
    confirm(page)
    expect(page.locator('#ssh-key-form .ssh-error')).to_be_visible()
    expect(page.locator('#ssh_cert')).to_have_value('synthetic-key')
    page.keyboard.press('Escape')
    expect(page.locator('#ssh-key-form')).to_be_hidden()
    expect(page.locator('#ssh_cert')).to_have_value('')
    expect(page.locator('#ssh-key-pass')).to_have_value('')
    open_action(page, 11, 'delete')
    confirm(page)
    expect(page.locator('#ssh-delete-form .ssh-error')).to_contain_text('in use')
    page.keyboard.press('Escape')
    expect(page.locator('#ssh-delete-form')).to_be_hidden()
    expect(page.locator('#ssh-table-11')).to_be_visible()
    expect(page.locator('#credentials option[value="11"]')).to_have_count(1)


def test_credentials_cannot_be_submitted_twice_while_pending(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin#ssh')
    page.locator('#add-ssh-button').click()
    page.locator('#new-ssh-add').fill('pending')
    page.locator('#ssh_user').fill('operator')
    pending = []
    page.route('**/server/cred', lambda route: pending.append(route))
    with page.expect_request('**/server/cred'):
        confirm(page)
    form = page.locator('#ssh-add-table')
    expect(form).to_have_attribute('inert', '')
    form.evaluate('node => node.requestSubmit()')
    page.keyboard.press('Escape')
    expect(form).to_be_visible()
    pending[0].continue_()
    expect(form).to_be_hidden()
    assert len(pending) == 1
    assert Cred.select().where(Cred.name == 'pending').count() == 1


@pytest.mark.parametrize('locale', ['ru', 'en', 'fr', 'es-ES', 'pt-br', 'zh'])
def test_ssh_dialogs_fit_small_screens(logged_in, product_url, locale):
    page = logged_in
    Cred.update(name='name-' + 'x' * 90).where(Cred.id == 11).execute()
    page.set_viewport_size({'width': 320, 'height': 640})
    page.context.add_cookies([{'name': 'lang', 'value': locale, 'url': product_url}])
    page.goto(product_url + '/admin#ssh')
    expect(page.locator('#ssh-table-11')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    for action in ('edit', 'upload', 'delete'):
        open_action(page, 11, action)
        dialog = page.locator('.admin-ssh-dialog:visible')
        expect(dialog).to_be_visible()
        assert dialog.evaluate('d => d.scrollWidth <= d.clientWidth')
        assert dialog.locator('form').evaluate('f => f.scrollWidth <= f.clientWidth')
        for button in dialog.locator('.ui-dialog-buttonpane button').all():
            expect(button).to_be_in_viewport()
        if action == 'edit':
            page.locator('#new-sshgroup-button').click()
            expect(page.locator('#new-sshgroup-menu')).to_be_visible()
            page.keyboard.press('Escape')
            expect(dialog).to_be_visible()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
