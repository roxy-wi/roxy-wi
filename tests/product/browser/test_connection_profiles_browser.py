import os
import re
from pathlib import Path

import pytest
from flask import request
from playwright.sync_api import expect

from app.modules.db.db_model import UserGroups
from tests.fixtures.certificate_runtime import make_pem
from tests.product.test_connection_profiles import body, profiles


pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium',
)]


def choose_action(row, name):
    """Open the shared Roxy-WI menu before selecting a row action."""
    row.locator('.admin-actions-toggle').click()
    row.get_by_role('menuitem', name=name, exact=True).click()


def test_profile_creation_edit_and_check_do_not_return_saved_password(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.routes.admin.connection_profiles.check_connection',
                        lambda value: {'status': 'connected', 'detail': 'Transport checked'})
    page = logged_in
    page.goto(product_url + '/admin/connections')
    page.get_by_role('button', name='New connection profile', exact=True).click()
    form = page.locator('#connection-profile-form')
    form.get_by_label('Name', exact=True).fill('Browser audit receiver')
    form.locator('[name=transport]').select_option('https')
    form.get_by_label('HTTPS receiver URL', exact=True).fill('https://audit.example.test/events')
    form.locator('[name=auth]').select_option('basic')
    form.get_by_label('Username', exact=True).fill('audit-user')
    form.get_by_label('Password', exact=True).fill('SyntheticBrowserPassword!')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#connection-profile-status')).to_have_text('Connection profile saved.')
    saved = page.request.get(product_url + '/admin/connection-profiles').json()['profiles'][0]
    assert saved['configured']['password'] is True
    assert saved['settings']['auth'] == 'basic'
    row = page.locator('#connection-profile-table tr').filter(has_text='Browser audit receiver')
    expect(row).to_have_count(1)
    search = page.locator('#connection-profile-filter')
    search.fill('Edit')
    expect(row).to_be_hidden()
    expect(page.locator('.profile-empty')).to_have_text('No matching results.')
    search.fill('  BROWSER AUDIT  ')
    expect(row).to_be_visible()
    expect(page.locator('.profile-empty')).to_be_hidden()
    choose_action(row, 'Edit')
    expect(form).to_be_visible()
    expect(form.get_by_label('Password', exact=True)).to_have_value('')
    expect(form.locator('[data-configured="password"]')).to_have_text('Configured')
    form.get_by_label('Name', exact=True).fill('Updated browser receiver')
    form.get_by_role('button', name='Save', exact=True).click()
    row = page.locator('#connection-profile-table tr').filter(has_text='Updated browser receiver')
    expect(row).to_have_count(1)
    expect(row).to_be_hidden()
    search.clear()
    expect(row).to_be_visible()
    choose_action(row, 'Test connection')
    expect(page.locator('#connection-profile-status')).to_have_text('Connection established. No application data was sent.')
    expect(row.locator('.admin-actions-toggle')).to_have_attribute('aria-expanded', 'false')
    expect(row.locator('.admin-actions-menu')).to_be_hidden()
    expect(page.locator('body')).not_to_contain_text('SyntheticBrowserPassword!')
    choose_action(row, 'Edit')
    expect(form.get_by_label('Password', exact=True)).to_have_value('')
    capture = os.environ.get('ROXYWI_CAPTURE_PROFILE_SCREENSHOTS')
    if capture:
        folder = Path(capture)
        folder.mkdir(parents=True, exist_ok=True)
        expect(page.locator('#nprogress')).to_have_count(0)
        page.screenshot(path=str(folder / 'connection-profiles-light.png'))
        page.evaluate("changeTheme('dark')")
        page.wait_for_timeout(300)
        page.screenshot(path=str(folder / 'connection-profiles-dark.png'))


def test_profile_names_are_rendered_as_text(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin/connections')
    page.get_by_role('button', name='New connection profile', exact=True).click()
    form = page.locator('#connection-profile-form')
    name = '<img src=x onerror="throw new Error(1)">'
    form.get_by_label('Name', exact=True).fill(name)
    form.get_by_label('Host', exact=True).fill('audit.example.test')
    form.get_by_role('button', name='Save', exact=True).click()
    expect(page.locator('#connection-profile-status')).to_have_text('Connection profile saved.')
    expect(page.locator('#connection-profile-table')).to_contain_text(name)
    expect(page.locator('#connection-profile-table img')).to_have_count(0)


def test_only_applicable_fields_are_visible_and_submitted(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin/connections')
    expect(page.locator('.profile-empty')).to_be_visible()
    page.locator('#connection-profile-new').click()
    form = page.locator('#connection-profile-form')
    transport = form.locator('[name=transport]')
    auth = form.locator('[name=auth]')
    expect(transport).to_have_value('tcp_tls')
    expect(form.locator('[name=port]')).to_have_value('6514')
    expect(form.locator('[name=framing]')).to_be_visible()
    expect(auth).to_be_hidden()
    expect(form.locator('[name=ca_pem]')).to_be_hidden()
    form.locator('summary').click()
    form.locator('[name=ca_pem]').fill('unused CA')
    expect(form.locator('[name^=clear_]:visible')).to_have_count(0)
    transport.select_option('https')
    expect(form.locator('[name=host]')).to_be_hidden()
    expect(form.locator('[name=framing]')).to_be_hidden()
    expect(form.locator('[name=port]')).to_be_hidden()
    form.locator('[name=name]').fill('Syslog')
    form.locator('[name=url]').fill('invalid')
    auth.select_option('basic')
    form.locator('[name=username]').fill('unused')
    form.locator('[name=password]').fill('unused')
    expect(form.locator('[name=token]')).to_be_hidden()
    auth.select_option('api_key')
    expect(form.locator('[name=username]')).to_be_hidden()
    expect(form.locator('[name=password]')).to_be_hidden()
    form.locator('[name=header_name]').fill('X-Test')
    form.locator('[name=token]').fill('unused')
    auth.select_option('bearer')
    expect(form.locator('[name=header_name]')).to_be_hidden()
    expect(form.locator('[name=token]')).to_be_visible()
    expect(form.locator('[name=token]')).to_have_value('')
    transport.select_option('tcp')
    expect(form.locator('details')).to_be_hidden()
    expect(form.locator('[name=framing]')).to_be_visible()
    expect(form.locator('[name=port]')).to_have_value('514')
    form.locator('[name=port]').fill('15514')
    transport.select_option('udp')
    expect(form.locator('[name=port]')).to_have_value('15514')
    expect(form.locator('[name=framing]')).to_be_hidden()
    expect(auth).to_be_hidden()
    form.locator('[name=host]').fill('logs.example.test')
    with page.expect_request('**/admin/connection-profiles') as request:
        form.locator('[type=submit]').click()
    expect(form).to_be_hidden()
    assert request.value.post_data_json == {
        'name': 'Syslog', 'transport': 'udp', 'enabled': True, 'timeout': 5,
        'host': 'logs.example.test', 'port': 15514, 'group_id': 1,
        'secrets': {}, 'clear_secrets': [],
    }


def test_change_auth_requires_explicit_removal_and_cancel_resets_form(logged_in, product, product_url):
    profiles.save(body(), group_id=1, role=1, actor_id=product.admin.user_id)
    page = logged_in
    page.goto(product_url + '/admin/connections')
    row = page.locator('#connection-profile-table tbody tr')
    form = page.locator('#connection-profile-form')
    choose_action(row, 'Edit')
    expect(form.locator('[name=group_id]')).to_be_disabled()
    expect(form.locator('[name=clear_password]')).to_be_visible()
    form.locator('[name=clear_password]').click()
    expect(form.locator('[name=auth]')).to_have_value('none')
    expect(form.locator('[name=clear_unused]')).to_be_checked()
    form.locator('[name=auth]').select_option('basic')
    form.locator('[name=password]').fill('unused')
    form.locator('[name=auth]').select_option('none')
    clear = form.locator('[name=clear_unused]')
    expect(clear).to_be_visible()
    expect(form.locator('.profile-clear-unused')).to_contain_text('Password')
    form.locator('[type=submit]').click()
    expect(form).to_be_visible()
    assert not clear.evaluate('field => field.checkValidity()')
    clear.check()
    page.keyboard.press('Escape')
    expect(form.locator('[name=password]')).to_have_value('')
    choose_action(row, 'Edit')
    expect(form.locator('[name=auth]')).to_have_value('basic')
    form.locator('[name=auth]').select_option('none')
    expect(clear).not_to_be_checked()
    clear.check()
    form.locator('[type=submit]').click()
    expect(page.locator('#connection-profile-status')).to_have_text('Connection profile saved.')
    saved = page.request.get(product_url + '/admin/connection-profiles').json()['profiles'][0]
    assert saved['revision'] == 2 and not saved['configured']['password']
    choose_action(row, 'Delete')
    page.get_by_role('dialog').get_by_role('button', name='Delete', exact=True).click()
    expect(page.locator('.profile-empty')).to_be_visible()


def test_legacy_inactive_fields_do_not_prevent_renaming(logged_in, product_url, product):
    profile = body(auth='bearer', username='old-user', header_name='X-Legacy', secrets={'token': 'synthetic'})
    profiles.save(profile, group_id=1, role=1, actor_id=product.admin.user_id)
    page = logged_in
    page.goto(product_url + '/admin/connections')
    choose_action(page.locator('#connection-profile-table tbody tr'), 'Edit')
    form = page.locator('#connection-profile-form')
    expect(form.locator('[name=username]')).to_be_hidden()
    expect(form.locator('[name=header_name]')).to_be_hidden()
    form.locator('[name=name]').fill('Renamed profile')
    form.locator('[type=submit]').click()
    expect(page.locator('#connection-profile-table')).to_contain_text('Renamed profile')
    saved = page.request.get(product_url + '/admin/connection-profiles').json()['profiles'][0]
    assert saved['configured']['token']


def test_removing_tls_requires_confirmation_for_saved_certificate(logged_in, product_url, product):
    certificate = make_pem(domains=('localhost',)).split('-----BEGIN PRIVATE KEY-----')[0]
    profile = dict(name='TLS', group_id=1, transport='tcp_tls', host='logs.example.test',
                   secrets={'ca_pem': certificate})
    profiles.save(profile, group_id=1, role=1, actor_id=product.admin.user_id)
    page = logged_in
    page.goto(product_url + '/admin/connections')
    choose_action(page.locator('#connection-profile-table tbody tr'), 'Edit')
    form = page.locator('#connection-profile-form')
    expect(form.locator('summary span')).to_be_visible()
    form.locator('summary').click()
    expect(form.locator('[name=ca_pem]')).to_have_value('')
    expect(form.locator('[name=clear_ca_pem]')).to_be_visible()
    expect(form.locator('[name=clear_client_key_pem]')).to_be_hidden()
    form.locator('[name=transport]').select_option('tcp')
    expect(form.locator('details')).to_be_hidden()
    expect(form.locator('.profile-clear-unused')).to_contain_text('Trusted CA certificate')
    form.locator('[name=clear_unused]').check()
    form.locator('[type=submit]').click()
    expect(page.locator('#connection-profile-status')).to_have_text('Connection profile saved.')
    saved = page.request.get(product_url + '/admin/connection-profiles').json()['profiles'][0]
    assert saved['settings']['transport'] == 'tcp'
    assert not saved['configured']['ca_pem']


def test_shared_profiles_are_read_only_for_group_admin(logged_in, product_url, product):
    profiles.save(body(group_id=0), group_id=1, role=1, actor_id=product.admin.user_id)
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    page = logged_in
    page.goto(product_url + '/admin/connections')
    row = page.locator('#connection-profile-table tbody tr')
    expect(row).to_contain_text('Shared across groups')
    expect(row.locator('.admin-actions')).to_have_count(0)
    page.locator('#connection-profile-new').click()
    expect(page.locator('#connection-profile-group_id option')).to_have_count(1)


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_profile_layout_and_failed_save(logged_in, product, product_url, theme):
    page = logged_in
    profiles.save(body(name='Профиль' * 16), group_id=1, role=1, actor_id=product.admin.user_id)
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.set_viewport_size({'width': 320, 'height': 640})
    page.goto(product_url + '/admin/connections')
    row = page.locator('#connection-profile-table tbody tr')
    expect(page.locator('.admin-help')).to_be_visible()
    search = page.locator('#connection-profile-filter')
    search.fill('нет совпадений')
    expect(page.locator('.profile-empty')).to_be_visible()
    expect(row).to_be_hidden()
    search.fill('профиль')
    expect(row.locator('.admin-actions-toggle')).to_be_in_viewport(ratio=1)
    assert page.evaluate('document.documentElement.scrollWidth') <= 320
    choose_action(row, 'Изменить')
    form = page.locator('#connection-profile-form')
    form.locator('summary').click()
    for width, height in ((320, 640), (390, 844), (640, 320), (1366, 768)):
        page.set_viewport_size({'width': width, 'height': height})
        expect(form.locator('[type=submit]')).to_be_in_viewport(ratio=1)
        expect(form.locator('#connection-profile-cancel')).to_be_in_viewport(ratio=1)
        assert form.evaluate('el => el.scrollWidth <= el.clientWidth')
        assert page.evaluate('document.documentElement.scrollWidth') <= width
    page.route('**/admin/connection-profiles/*', lambda route: route.fulfill(
        status=409, json={'code': 'stale_revision', 'error': 'Profile changed'}))
    form.locator('[name=name]').fill('Новая версия')
    form.locator('[type=submit]').click()
    expect(form.locator('[role=alert]')).to_have_text('Профиль изменён. Обновите страницу и повторите попытку.')
    expect(page.locator('#toast-container .toast-error')).to_have_count(0)
    expect(form.locator('[name=name]')).to_have_value('Новая версия')
    expect(form.locator('[type=submit]')).to_be_enabled()
    form.locator('#connection-profile-cancel').click()
    expect(form).to_be_hidden()


def test_localized_check_and_error_ignore_english_api_fallback(logged_in, product_url, monkeypatch):
    profiles.save(body(), group_id=1, role=1, actor_id=1)
    monkeypatch.setattr('app.routes.admin.connection_profiles.check_connection',
                        lambda _: dict(status='rejected', detail='English fallback', http_status=405))
    page = logged_in
    page.context.add_cookies([dict(name='lang', value='fr', url=product_url)])
    page.goto(product_url + '/admin/connections')
    choose_action(page.locator('#connection-profile-table tbody tr'), 'Tester la connexion')
    status = page.locator('#connection-profile-status')
    expect(status).to_have_text('Le serveur a refusé la requête HEAD. (HTTP 405)')
    if os.environ.get('ROXYWI_CAPTURE_TRANSLATION'):
        expect(page.locator('#nprogress')).to_have_count(0)
        page.screenshot(path=os.environ['ROXYWI_CAPTURE_TRANSLATION'])
    page.locator('#connection-profile-new').click()
    form = page.locator('#connection-profile-form')
    form.locator('[name="name"]').fill('Invalid')
    form.locator('[name="transport"]').select_option('https')
    form.locator('[name="url"]').fill('http://invalid.example.test')
    form.locator('[type="submit"]').click()
    expect(form.locator('[role=alert]')).to_have_text('Vérifiez la destination, le transport et les identifiants.')


def test_cached_previous_asset_is_replaced_on_normal_reload(logged_in, app, product_url, monkeypatch):
    from app.routes.admin import connection_profiles as routes

    profiles.save(body(), group_id=1, role=1, actor_id=1)
    monkeypatch.setattr(routes, 'check_connection',
                        lambda _: {'status': 'rejected', 'detail': 'English fallback', 'http_status': 405})
    old_version = '10.2-3'
    old_path = '/static/js/admin/connection_profiles.js?v=' + old_version
    previous_release = True
    render = routes.render_template
    send_static = app.view_functions['static']
    old_requests = []

    def render_release(*args, **kwargs):
        html = render(*args, **kwargs)
        if previous_release:
            return re.sub(r'(connection_profiles\.js\?v=)[^"]+', r'\g<1>' + old_version, html)
        return html

    def send_release(filename):
        if request.full_path == old_path:
            old_requests.append(request.full_path)
            return app.response_class(
                'window.previousProfileAsset = true;',
                mimetype='application/javascript',
                headers={'Cache-Control': 'public, max-age=86400'},
            )
        return send_static(filename=filename)

    monkeypatch.setattr(routes, 'render_template', render_release)
    monkeypatch.setitem(app.view_functions, 'static', send_release)
    page = logged_in
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.goto(product_url + '/admin/connections?before-upgrade=1')
    assert page.evaluate('window.previousProfileAsset') is True
    page.goto(product_url + '/admin/connections?before-upgrade=2')
    assert page.evaluate('window.previousProfileAsset') is True
    assert old_requests == [old_path]  # The second navigation used Chromium's cache.

    previous_release = False
    page.reload()
    assert page.locator('script[src*="connection_profiles.js"]').get_attribute('src') != old_path
    assert page.evaluate('window.previousProfileAsset') is None
    choose_action(page.locator('#connection-profile-table tbody tr'), 'Проверить подключение')
    expect(page.locator('#connection-profile-status')).to_have_text('Сервер не принял запрос HEAD. (HTTP 405)')
