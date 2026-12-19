import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium',
)]


def choose(page, field, value, label):
    locator = page.locator('#audit-receiver-'+field)
    if locator.is_visible():
        locator.select_option(value)
    else:
        page.locator('#audit-receiver-'+field+'-button').click()
        page.locator('#audit-receiver-'+field+'-menu').get_by_role('option', name=label, exact=True).click()


def test_receiver_create_edit_and_safe_connection_check(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.routes.admin.audit_routes.check_connection',
                        lambda value: {'status': 'connected', 'detail': 'Connection checked'})
    page = logged_in
    page.goto(product_url+'/admin/audit')
    page.get_by_role('button', name='New audit receiver', exact=True).click()
    form = page.locator('#audit-receiver-form')
    expect(form).to_be_visible()
    expect(form.locator('#audit-profile-select')).to_be_visible()
    form.get_by_label('Name', exact=True).fill('Central security audit')
    choose(page, 'transport', 'https', 'HTTPS')
    form.get_by_label('HTTPS receiver URL', exact=True).fill('https://audit.example.test/events')
    choose(page, 'auth', 'bearer', 'Bearer')
    form.get_by_label('Token or API key', exact=True).fill('SyntheticBrowserToken!')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Central security audit')
    expect(row).to_have_count(1)
    row.get_by_role('button', name='Edit', exact=True).click()
    expect(form.get_by_label('Token or API key', exact=True)).to_have_value('')
    expect(page.locator('#audit-receiver-queue')).to_contain_text('Waiting')
    expect(form.locator('[data-configured="token"]')).to_have_text('Configured')
    form.get_by_label('Name', exact=True).fill('Updated security audit')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Updated security audit')
    expect(row).to_have_count(1)
    row.get_by_role('button', name='Test connection', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Connection checked')
    expect(page.locator('body')).not_to_contain_text('SyntheticBrowserToken!')
    assert 'SyntheticBrowserToken!' not in page.request.get(product_url+'/admin/audit-receivers').text()
    def confirm_requeue(dialog):
        assert 'pending and failed' in dialog.message and 'CURRENT' in dialog.message
        assert 'duplicated' in dialog.message
        dialog.accept()
    page.once('dialog', confirm_requeue)
    with page.expect_request(lambda request: request.url.endswith('/retry') and request.method == 'POST') as requeue:
        row.get_by_role('button', name='Requeue undelivered', exact=True).click()
    assert requeue.value.post_data_json == {'revision': 2, 'include_pending': True}
    expect(page.locator('#audit-receiver-status')).to_contain_text('Requeued:')
    capture = os.environ.get('ROXYWI_CAPTURE_AUDIT_SCREENSHOTS')
    if capture:
        folder = Path(capture)
        folder.mkdir(parents=True, exist_ok=True)
        row.get_by_role('button', name='Edit', exact=True).click()
        expect(form.get_by_label('Token or API key', exact=True)).to_have_value('')
        expect(page.locator('#nprogress')).to_have_count(0)
        page.screenshot(path=str(folder/'external-audit-light.png'))
        page.evaluate("changeTheme('dark')")
        page.wait_for_timeout(300)
        page.screenshot(path=str(folder/'external-audit-dark.png'))


def test_receiver_name_is_text_and_defaults_to_tls(logged_in, product_url):
    page = logged_in
    page.goto(product_url+'/admin/audit')
    page.get_by_role('button', name='New audit receiver', exact=True).click()
    form = page.locator('#audit-receiver-form')
    expect(form.locator('[name="transport"]')).to_have_value('tcp_tls')
    expect(form.get_by_label('Port', exact=True)).to_have_value('6514')
    name = '<img src=x onerror=alert(1)>'
    form.get_by_label('Name', exact=True).fill(name)
    form.get_by_label('Host', exact=True).fill('audit.example.test')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    expect(page.locator('#audit-receiver-table')).to_contain_text(name)
    expect(page.locator('#audit-receiver-table img')).to_have_count(0)


def test_disabled_receiver_delete_preserves_pending_work_then_allows_safe_cleanup(logged_in, product_url, product):
    from app.modules.db.db_model import AuditDelivery, AuditDestination, AuditEvent
    page = logged_in
    page.goto(product_url+'/admin/audit')
    page.get_by_role('button', name='New audit receiver', exact=True).click()
    form = page.locator('#audit-receiver-form')
    form.get_by_label('Name', exact=True).fill('Retired audit receiver')
    form.get_by_label('Host', exact=True).fill('retired.example.test')
    form.get_by_role('button', name='Save', exact=True).click()
    row = page.locator('#audit-receiver-table tr').filter(has_text='Retired audit receiver')
    expect(row.get_by_role('button', name='Delete', exact=True)).to_have_count(0)
    row.get_by_role('button', name='Edit', exact=True).click()
    form.locator('[name="enabled"]').uncheck(force=True)
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    def confirm(dialog):
        assert 'Audit event history is retained' in dialog.message
        dialog.accept()
    page.on('dialog', confirm)
    row.get_by_role('button', name='Delete', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_contain_text('Undelivered work must finish')
    assert AuditDestination.select().count() == 1 and AuditDelivery.select().count() > 0
    AuditDelivery.update(status='receiver_accepted', claim_token=None, claim_expires_at=None).execute()
    row.get_by_role('button', name='Delete', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver deleted.')
    expect(row).to_have_count(0)
    assert AuditDestination.select().count() == AuditDelivery.select().count() == 0
    assert AuditEvent.select().where(AuditEvent.event_type == 'audit.receiver.deleted').exists()


def test_global_receiver_selects_only_globally_shared_profiles(logged_in, product_url, product):
    from app.modules.integrations import connection_profiles
    actor = dict(group_id=1, role=1, actor_id=product.admin.user_id)
    settings = {'transport': 'https', 'url': 'https://audit.example.test/events', 'auth': 'none'}
    local = connection_profiles.save({**settings, 'name': 'Group audit profile', 'group_id': 1}, **actor)
    shared = connection_profiles.save({**settings, 'name': 'Global audit profile', 'group_id': 0}, **actor)
    page = logged_in
    page.goto(product_url + '/admin/audit')
    page.get_by_role('button', name='New audit receiver', exact=True).click()
    form = page.locator('#audit-receiver-form')
    selector = form.locator('#audit-receiver-profile_id')
    expect(selector.locator(f'option[value="{local["id"]}:1"]')).to_have_count(1)
    choose(page, 'group_id', '0', 'Shared across groups')
    expect(selector.locator(f'option[value="{local["id"]}:1"]')).to_have_count(0)
    expect(selector.locator(f'option[value="{shared["id"]}:1"]')).to_have_count(1)
    choose(page, 'profile_id', f'{shared["id"]}:1', 'Global audit profile (r1)')
    form.get_by_label('Name', exact=True).fill('Global browser audit')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Global browser audit')
    connection_profiles.save({**settings, 'name': 'Global audit profile', 'group_id': 0, 'revision': 1,
                              'url': 'https://new-audit.example.test/events'}, profile_id=shared['id'], **actor)
    page.reload()
    row.get_by_role('button', name='Edit', exact=True).click()
    expect(selector).to_have_value(f'{shared["id"]}:1')
    expect(selector.locator(f'option[value="{shared["id"]}:2"]')).to_have_count(1)
    form.get_by_label('Name', exact=True).fill('Updated global browser audit')
    with page.expect_request(lambda r: '/admin/audit-receivers/' in r.url and r.method == 'PUT') as kept:
        form.get_by_role('button', name='Save', exact=True).click()
    assert kept.value.post_data_json['profile_revision'] == 1
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')

    row = page.locator('#audit-receiver-table tr').filter(has_text='Updated global browser audit')
    row.get_by_role('button', name='Edit', exact=True).click()
    choose(page, 'profile_id', f'{shared["id"]}:2', 'Global audit profile (r2)')
    with page.expect_request(lambda r: '/admin/audit-receivers/' in r.url and r.method == 'PUT') as adopted:
        form.get_by_role('button', name='Save', exact=True).click()
    assert adopted.value.post_data_json['profile_revision'] == 2
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')


def test_choose_pinned_syslog_profile(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin/connections')
    page.locator('#connection-profile-new').click()
    editor = page.locator('#connection-profile-form')
    editor.locator('[name=name]').fill('Syslog')
    editor.locator('[name=host]').fill('syslog.example.test')
    with page.expect_response(lambda r: r.url.endswith('/connection-profiles') and r.request.method == 'POST') as saved:
        editor.locator('[type=submit]').click()
    assert saved.value.status == 201
    ref = str(saved.value.json()['id']) + ':1'
    page.goto(product_url + '/admin/audit')
    page.locator('#audit-receiver-new').click()
    form = page.locator('#audit-receiver-form')
    form.locator('[name=name]').fill('Shared syslog')
    expect(form.locator(f'option[value="{ref}"]')).to_have_count(1)
    choose(page, 'profile_id', ref, 'Syslog (r1)')
    expect(form.locator('[name=host]')).to_be_hidden()
    expect(form.locator('fieldset')).to_be_hidden()
    if os.environ.get('ROXYWI_CAPTURE_NATIVE'):
        page.wait_for_timeout(1200)
        form.screenshot(path=str(Path(os.environ['ROXYWI_CAPTURE_NATIVE']) / 'pinned-audit.png'))
    with page.expect_response(lambda r: r.url.endswith('/audit-receivers') and r.request.method == 'POST') as sent:
        form.locator('[type=submit]').click()
    assert sent.value.status == 201
    assert sent.value.json()['profile_revision'] == 1
