"""Exercise the backup tab against the product database without running remote jobs."""
import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import Backup, BackupSchedule, Cred, GitSetting, S3Backup, Server, UserGroups
from app.modules.service import backup as backup_service


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


def choose(page, field, label):
    page.locator(f'#{field}-button').click()
    page.locator(f'#{field}-menu').get_by_role('option', name=label, exact=True).click()


def action(row, name):
    row.locator('.admin-actions-toggle').click()
    row.locator(f'.admin-action-item.backup-{name}').click()


def submit(page):
    page.locator('.admin-backup-dialog:visible .ui-dialog-buttonpane button').first.click()


def test_remote_save_edit_clone_and_delete(logged_in, product_url, product):
    page = logged_in
    page.goto(product_url + '/admin#backup')
    page.locator('#add-backup-button').click()
    expect(page.locator('#backup-credentials option[value="11"]')).to_have_count(0)
    expect(page.locator('#backup-server option[value="22"]')).to_have_count(0)
    page.keyboard.press('Escape')

    name = "O'Brien <edge>"
    Server.update(hostname=name).where(Server.server_id == 11).execute()
    Cred.update(key_enabled=1, name=name).where(Cred.id == 11).execute()
    Cred.create(id=21, name='Private key', username='ops', group_id=2, key_enabled=1)
    page.locator('#admin-tabs a[href="#ssh"]').click()
    page.locator('#admin-tabs-backup').click()
    page.locator('#add-backup-button').click()
    expect(page.locator('#backup-credentials option[value="21"]')).to_have_count(0)
    expect(page.locator('#backup-server option[value="11"]')).to_have_text(name)
    expect(page.locator('#backup-credentials option[value="11"]')).to_have_text(name)
    choose(page, 'backup-server', name)
    choose(page, 'backup-credentials', name)
    page.locator('#rserver').fill('backup.example.test')
    page.locator('#rpath').fill('/srv/configs')
    page.locator('#backup-description').fill(name)
    with page.expect_response('**/server/backup') as created:
        submit(page)
    assert created.value.status == 202
    assert created.value.request.post_data_json['server_id'] == '11'
    job = Backup.get()
    row = page.locator(f'#backup-table-{job.id}')
    expect(row.locator('.backup-description')).to_have_text(name)
    expect(row.locator('edge')).to_have_count(0)
    expect(row).to_contain_text('Next run')
    row.locator('.backup-name').click()
    expect(page.locator('#backup-server')).to_be_disabled()
    expect(page.locator('#backup-description')).to_have_value(name)
    choose(page, 'backup-time', 'Daily')
    with page.expect_response(f'**/api/server/backup/fs/{job.id}') as changed:
        submit(page)
    assert changed.value.status == 202
    expect(row).to_contain_text('Daily')
    assert Backup.get().time == 'daily'
    assert Backup.get().description == job.description
    action(row, 'clone')
    expect(page.locator('#backup-server')).to_have_value('')
    expect(page.locator('#backup-time')).to_have_value('daily')
    expect(page.locator('#backup-credentials')).to_have_value('11')
    expect(page.locator('#backup-description')).to_have_value(name)
    page.keyboard.press('Escape')
    action(row, 'delete')
    expect(page.locator('#backup-delete-form')).to_contain_text(name)
    submit(page)
    expect(row).to_have_count(0)
    assert not Backup.select().exists()
    assert not BackupSchedule.select().exists()


def test_s3_clone_drops_keys_and_failed_edit_preserves_the_row(logged_in, product_url, product):
    page = logged_in
    page.goto(product_url + '/admin#backup')
    page.locator('#add-backup-s3-button').click()
    choose(page, 's3-backup-server', 'Product HAProxy')
    page.locator('#s3_server').fill('https://s3.example.test')
    page.locator('#s3_bucket').fill('nightly')
    page.locator('#s3_access_key').fill('synthetic-access')
    page.locator('#s3_secret_key').fill('synthetic-secret')
    page.locator('#s3-backup-description').fill('Nightly copies')
    submit(page)
    row = page.locator('#ajax-backup-s3-table .admin-row')
    expect(row).to_contain_text('Nightly copies')
    expect(page.locator('#s3-backup-add-table')).to_have_count(0)
    assert 'synthetic-secret' not in page.content()
    action(row, 'clone')
    expect(page.locator('#s3-backup-server')).to_have_value('')
    expect(page.locator('#s3-backup-description')).to_have_value('Nightly copies')
    expect(page.locator('#s3_bucket')).to_have_value('nightly')
    expect(page.locator('#s3_secret_key')).to_have_value('')
    expect(page.locator('#s3_access_key')).to_have_value('')
    page.keyboard.press('Escape')
    action(row, 'edit')
    page.locator('#s3_bucket').fill('changed')
    submit(page)
    expect(page.locator('#s3-backup-add-table .admin-error')).to_contain_text('required')
    page.locator('#s3_access_key').fill('replacement-access')
    page.locator('#s3_secret_key').fill('replacement-secret')
    page.route('**/api/server/backup/s3/*', lambda route: route.fulfill(status=409), times=1)
    submit(page)
    expect(page.locator('#s3-backup-add-table .admin-error')).to_contain_text('running')
    expect(row).to_contain_text('nightly')
    submit(page)
    expect(row).to_contain_text('changed')
    assert S3Backup.get().bucket == 'changed'
    assert 'replacement-secret' not in page.content()
    action(row, 'delete')
    submit(page)
    expect(row).to_have_count(0)
    assert not S3Backup.select().exists()


def test_git_period_and_description_survive_refresh(logged_in, product_url, product, monkeypatch):
    page = logged_in
    monkeypatch.setattr('app.routes.server.routes.common.is_tool', lambda name: True)
    Cred.update(key_enabled=1).where(Cred.id == 11).execute()
    calls = []

    def queue(inv, hosts, playbook, label):
        calls.append(inv['server']['hosts'][product.server.ip])
        return 42

    monkeypatch.setattr(backup_service.installation_mod, 'run_ansible_thread', queue)
    page.goto(product_url + '/admin#backup')
    page.locator('#backup-git-li').click()
    page.locator('#add-git-button').click()
    choose(page, 'git-server', 'Product HAProxy')
    page.locator('#git-service-button').click()
    page.locator('#git-service-menu .ui-menu-item:not(.ui-state-disabled)').first.click()
    choose(page, 'git-credentials', 'Product SSH')
    choose(page, 'git-time', 'Daily')
    page.locator('#git-description').fill('Configuration history')
    page.locator('label[for="git-init"]').click()
    submit(page)
    expect(page.locator('#git-add-table .admin-error')).to_contain_text('required')
    assert not calls
    page.locator('#git-repo').fill('git@example.test:ops/configs.git')
    with page.expect_response('**/server/backup/git') as saved:
        submit(page)
    assert saved.value.status == 202
    assert calls[0]['INIT'] and calls[0]['PERIOD'] == 'daily'
    row = page.locator(f'#git-table-{GitSetting.get().id}')
    expect(row).to_contain_text('Daily')
    expect(row).to_contain_text('Configuration history')
    page.locator('#backup-filter').fill('unknown')
    expect(row).to_be_hidden()
    page.locator('#backup-filter').fill('configs.git')
    with page.expect_response('**/server/backup'):
        page.locator('#backup-refresh').click()
    expect(page.locator('#backup-refresh')).to_be_enabled()
    expect(row).to_be_visible()
    expect(row).to_contain_text('Daily')
    expect(row).to_contain_text('Configuration history')
    action(row, 'delete')
    submit(page)
    expect(row).to_have_count(0)
    assert calls[1]['DELJOB'] == 1
    assert not GitSetting.select().exists()


@pytest.mark.parametrize(('width', 'theme'), [(320, 'dark'), (390, 'light'), (1024, 'dark'), (1366, 'light')])
def test_backup_mobile_layout_and_reload_recovery(logged_in, product_url, width, theme):
    page = logged_in
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.set_viewport_size({'width': width, 'height': 655})
    page.route('**/server/backup', lambda route: route.fulfill(status=503), times=1)
    page.goto(product_url + '/admin#backup')
    expect(page.locator('#backup-status')).to_contain_text('Не удалось')
    page.locator('#backup-refresh').click()
    expect(page.locator('#ajax-backup-table + .admin-list-empty')).to_have_text('Заданий пока нет.')
    expect(page.locator('#ajax-backup-table + .admin-list-empty')).to_be_visible()
    for button in ('add-backup-button', 'add-backup-s3-button'):
        page.locator('#' + button).click()
        dialog = page.locator('.admin-backup-dialog:visible')
        expect(dialog).to_be_visible()
        assert dialog.evaluate('el => el.scrollWidth <= el.clientWidth')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        bounds = dialog.bounding_box()
        assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
        expect(dialog.locator('.ui-dialog-buttonpane button').first).to_be_in_viewport()
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)


def test_group_admin_has_read_only_backup_list(logged_in, product_url, product):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    Backup.create(server_id='11', rserver='backup.example.test', rpath='/srv/configs',
                  cred_id=11, time='weekly', type='backup', description='Existing job')
    page = logged_in
    page.goto(product_url + '/admin#backup')
    expect(page.locator('#ajax-backup-table')).to_contain_text('Existing job')
    expect(page.locator('#backup .admin-actions-toggle, #backup .backup-add, #backup-editors')).to_have_count(0)
