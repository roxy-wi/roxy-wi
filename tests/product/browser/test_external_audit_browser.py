import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.product.test_external_audit import receiver, receiver_profile

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium',
)]


def choose(page, field, value):
    page.locator('#audit-receiver-' + field).select_option(value)


def choose_action(row, name):
    """Choose one action from the receiver's menu."""
    row.locator('.admin-actions-toggle').click()
    row.get_by_role('menuitem', name=name, exact=True).click()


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
    choose(page, 'transport', 'https')
    form.get_by_label('HTTPS receiver URL', exact=True).fill('https://audit.example.test/events')
    choose(page, 'auth', 'bearer')
    form.get_by_label('Token or API key', exact=True).fill('SyntheticBrowserToken!')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Central security audit')
    expect(row).to_have_count(1)
    search = page.locator('#audit-receiver-filter')
    search.fill('unmatched')
    expect(row).to_be_hidden()
    expect(page.locator('.profile-empty')).to_be_visible()
    search.fill('https')
    expect(row).to_be_visible()
    expect(page.locator('.profile-empty')).to_be_hidden()
    choose_action(row, 'Edit')
    expect(form.get_by_label('Token or API key', exact=True)).to_have_value('')
    expect(page.locator('#audit-receiver-queue')).to_contain_text('Waiting')
    expect(form.locator('[data-configured="token"]')).to_have_text('Configured')
    form.get_by_label('Name', exact=True).fill('Updated security audit')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Updated security audit')
    expect(row).to_have_count(1)
    choose_action(row, 'Test connection')
    expect(page.locator('#audit-receiver-status')).to_have_text('Connection checked')
    expect(page.locator('body')).not_to_contain_text('SyntheticBrowserToken!')
    assert 'SyntheticBrowserToken!' not in page.request.get(product_url+'/admin/audit-receivers').text()
    choose_action(row, 'Requeue undelivered')
    dialog = page.get_by_role('dialog')
    expect(dialog).to_contain_text('pending and failed')
    expect(dialog).to_contain_text('CURRENT')
    expect(dialog).to_contain_text('duplicated')
    with page.expect_request(lambda request: request.url.endswith('/retry') and request.method == 'POST') as requeue:
        dialog.get_by_role('button', name='Requeue undelivered', exact=True).click()
    assert requeue.value.post_data_json == {'revision': 2, 'include_pending': True}
    expect(page.locator('#audit-receiver-status')).to_contain_text('Requeued:')
    capture = os.environ.get('ROXYWI_CAPTURE_AUDIT_SCREENSHOTS')
    if capture:
        folder = Path(capture)
        folder.mkdir(parents=True, exist_ok=True)
        choose_action(row, 'Edit')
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
    expect(row).to_be_visible()
    expect(row.locator('[data-action="delete"]')).to_have_count(0)
    choose_action(row, 'Edit')
    form.locator('[name="enabled"]').uncheck(force=True)
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    dialog = page.get_by_role('dialog')
    expect(row.locator('[data-action="delete"]')).to_have_count(1)
    choose_action(row, 'Delete')
    expect(dialog).to_contain_text('Audit event history is retained')
    dialog.get_by_role('button', name='Delete', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_contain_text('Undelivered work must finish')
    assert AuditDestination.select().count() == 1 and AuditDelivery.select().count() > 0
    AuditDelivery.update(status='receiver_accepted', claim_token=None, claim_expires_at=None).execute()
    choose_action(row, 'Delete')
    dialog.get_by_role('button', name='Delete', exact=True).click()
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
    form.get_by_role('radio', name='Connection profile').check()
    selector = form.locator('#audit-receiver-profile_id')
    expect(selector.locator(f'option[value="{local["id"]}:1"]')).to_have_count(1)
    choose(page, 'profile_id', f'{local["id"]}:1')
    choose(page, 'group_id', '0')
    expect(selector).to_have_value('')
    expect(form.locator('#audit-profile-endpoint')).to_be_empty()
    expect(selector.locator(f'option[value="{local["id"]}:1"]')).to_have_count(0)
    expect(selector.locator(f'option[value="{shared["id"]}:1"]')).to_have_count(1)
    choose(page, 'profile_id', f'{shared["id"]}:1')
    expect(form.locator('#audit-manual-connection')).to_be_hidden()
    preview = form.locator('#audit-profile-endpoint')
    expect(preview).to_have_text('HTTPS · https://audit.example.test/events')
    form.get_by_label('Name', exact=True).fill('Global browser audit')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')
    row = page.locator('#audit-receiver-table tr').filter(has_text='Global browser audit')
    connection_profiles.save({**settings, 'name': 'Global audit profile', 'group_id': 0, 'revision': 1,
                              'url': 'https://new-audit.example.test/events'}, profile_id=shared['id'], **actor)
    page.reload()
    choose_action(row, 'Edit')
    expect(selector).to_have_value(f'{shared["id"]}:1')
    expect(preview).to_have_text('HTTPS · https://audit.example.test/events')
    expect(selector.locator(f'option[value="{shared["id"]}:2"]')).to_have_count(1)
    form.get_by_label('Name', exact=True).fill('Updated global browser audit')
    with page.expect_request(lambda r: '/admin/audit-receivers/' in r.url and r.method == 'PUT') as kept:
        form.get_by_role('button', name='Save', exact=True).click()
    assert kept.value.post_data_json['profile_revision'] == 1
    assert 'connection' not in kept.value.post_data_json
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')

    row = page.locator('#audit-receiver-table tr').filter(has_text='Updated global browser audit')
    choose_action(row, 'Edit')
    choose(page, 'profile_id', f'{shared["id"]}:2')
    expect(preview).to_have_text('HTTPS · https://new-audit.example.test/events')
    with page.expect_request(lambda r: '/admin/audit-receivers/' in r.url and r.method == 'PUT') as adopted:
        form.get_by_role('button', name='Save', exact=True).click()
    assert adopted.value.post_data_json['profile_revision'] == 2
    expect(page.locator('#audit-receiver-status')).to_have_text('Audit receiver saved.')


def test_switching_to_profile_excludes_manual_credentials_and_preserves_filters(logged_in, product_url, product):
    profile = receiver_profile(product)
    page = logged_in
    page.goto(product_url + '/admin/audit')
    page.locator('#audit-receiver-new').click()
    form = page.locator('#audit-receiver-form')
    form.get_by_label('Name', exact=True).fill('Filtered audit')
    choose(page, 'transport', 'https')
    choose(page, 'auth', 'bearer')
    form.locator('[name=token]').fill('SyntheticUnusedValue')
    form.get_by_role('radio', name='Connection profile').check()
    expect(form.locator('[name=token]')).to_be_hidden()
    expect(form.locator('[name=url]')).to_be_disabled()
    choose(page, 'profile_id', f'{profile["id"]}:1')
    form.get_by_label('All events').uncheck()
    save = form.get_by_role('button', name='Save', exact=True)
    save.click()
    expect(form.get_by_role('alert')).to_contain_text('Select at least one')
    form.get_by_label('auth.login', exact=True).check()
    form.locator('[name=events]').fill('change.scheduled, auth.login')
    with page.expect_request(lambda r: r.url.endswith('/audit-receivers') and r.method == 'POST') as sent:
        save.click()
    assert sent.value.post_data_json == {
        'name': 'Filtered audit', 'enabled': True, 'group_id': 1,
        'events': ['auth.login', 'change.scheduled'], 'profile_id': profile['id'], 'profile_revision': 1,
    }
    row = page.locator('#audit-receiver-table tbody tr')
    choose_action(row, 'Edit')
    expect(form.get_by_label('auth.login', exact=True)).to_be_checked()
    expect(form.locator('[name=events]')).to_have_value('change.scheduled')
    form.get_by_role('radio', name='Enter manually').check()
    expect(form.locator('[name=host]')).to_have_value('')
    choose(page, 'transport', 'https')
    choose(page, 'auth', 'bearer')
    expect(form.locator('[name=token]')).to_have_value('')
    expect(form.locator('[data-configured=token]')).to_be_hidden()
    form.locator('#audit-receiver-cancel').click()
    page.locator('#audit-receiver-new').click()
    expect(form.get_by_label('All events')).to_be_checked()
    expect(form.locator('[name=events]')).to_have_value('')
    expect(form.locator('[name=transport]')).to_have_value('tcp_tls')


def test_manual_receiver_without_profiles_survives_queue_and_save_errors(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.modules.audit.destinations.shared_profiles', lambda: None)
    page = logged_in
    page.route('**/admin/audit-status', lambda route: route.fulfill(status=503, json={'error': 'Queue unavailable'}))
    page.goto(product_url + '/admin/audit')
    expect(page.locator('#audit-receiver-queue')).to_have_text('Queue unavailable')
    page.locator('#audit-receiver-new').click()
    form = page.locator('#audit-receiver-form')
    expect(form.locator('#audit-profile-select')).to_be_hidden()
    form.get_by_label('Name', exact=True).fill('Manual syslog')
    choose(page, 'transport', 'udp')
    expect(form.locator('[name=port]')).to_have_value('514')
    expect(form.locator('[name=framing]')).to_be_hidden()
    expect(form.locator('.profile-tls')).to_be_hidden()
    form.locator('[name=host]').fill('logs.example.test')
    page.route('**/admin/audit-receivers', lambda route: route.fulfill(
        status=409, json={'error': 'Receiver changed'}
    ), times=1)
    save = form.get_by_role('button', name='Save', exact=True)
    save.click()
    expect(form.get_by_role('alert')).to_have_text('Receiver changed')
    expect(form.locator('[name=host]')).to_have_value('logs.example.test')
    with page.expect_request(lambda r: r.url.endswith('/audit-receivers') and r.method == 'POST') as sent:
        save.click()
    assert sent.value.post_data_json['connection'] == {
        'transport': 'udp', 'host': 'logs.example.test', 'port': 514, 'timeout': 5,
        'secrets': {}, 'clear_secrets': [],
    }
    expect(page.locator('#audit-receiver-table')).to_contain_text('Manual syslog')


@pytest.mark.browser_context_args(is_mobile=True, has_touch=True)
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_audit_edit_and_filter_fit_small_phone(logged_in, product_url, product, theme):
    receiver(product, name='Audit' * 24)
    page = logged_in
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.set_viewport_size({'width': 320, 'height': 700})
    page.goto(product_url + '/admin/audit')
    expect(page.locator('.admin-help')).to_be_visible()
    row = page.locator('#audit-receiver-table tbody tr')
    row.locator('.admin-actions-toggle').tap()
    row.locator('[data-action=edit]').tap()
    form = page.locator('#audit-receiver-form')
    expect(form.locator('.profile-hint')).to_be_visible()
    form.locator('[name=all_events]').tap()
    form.locator('[value="audit.delivery.retry_requested"]').tap()
    expect(form.locator('[type=submit]')).to_be_in_viewport(ratio=1)
    assert form.locator('.profile-editor-body').evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    form.locator('#audit-receiver-cancel').tap()
    expect(form).to_be_hidden()
    expect(page.locator('#audit-receiver-status')).to_be_empty()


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
    form.get_by_role('radio', name='Connection profile').check()
    expect(form.locator(f'option[value="{ref}"]')).to_have_count(1)
    choose(page, 'profile_id', ref)
    expect(form.locator('[name=host]')).to_be_hidden()
    expect(form.locator('#audit-manual-connection')).to_be_hidden()
    expect(form.locator('#audit-profile-endpoint')).to_have_text('TCP + TLS · syslog.example.test:6514')
    if os.environ.get('ROXYWI_CAPTURE_NATIVE'):
        form.screenshot(path=str(Path(os.environ['ROXYWI_CAPTURE_NATIVE']) / 'pinned-audit.png'))
    with page.expect_response(lambda r: r.url.endswith('/audit-receivers') and r.request.method == 'POST') as sent:
        form.locator('[type=submit]').click()
    assert sent.value.status == 201
    assert sent.value.json()['profile_revision'] == 1
