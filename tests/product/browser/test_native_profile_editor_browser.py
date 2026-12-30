import os
import re

import pytest
from flask import request
from playwright.sync_api import expect

from app.modules.integrations import provider_profiles as native
from tests.product.test_connection_profiles import body, profiles

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


def test_native_purpose_editor_preserves_and_assigns_explicit_revision(logged_in, product_url, monkeypatch):
    spec = native.Provider('Demo', 'https', 'token', lambda g: {'42': native.Owner('Demo owner', identity='synthetic-owner')},
                           url='https://demo.example.test/send')
    monkeypatch.setitem(native.registry(), 'demo', spec)
    page = logged_in
    page.goto(product_url + '/admin/connections')
    page.locator('#connection-profile-new').click()
    form = page.locator('#connection-profile-form')
    form.locator('[name=purpose]').select_option('demo')
    expect(form.locator('[name=transport]')).to_have_value('https')
    expect(form.locator('[name=transport]')).to_be_disabled()
    expect(form.locator('[name=url]')).to_have_value(spec.url)
    expect(form.locator('[name=url]')).not_to_be_editable()
    expect(form.locator('[name=auth]')).to_be_hidden()
    expect(form.locator('[name=password]')).to_be_hidden()
    expect(form.locator('[name=token]')).to_be_visible()
    form.locator('[name=name]').fill('Native demo')
    form.locator('[name=token]').fill('synthetic-native-token')
    with page.expect_response('**/admin/connection-profiles') as response:
        form.locator('[type=submit]').click()
    assert response.value.status == 201, response.value.text()
    saved = response.value.json()
    assert saved['settings']['purpose'] == 'demo' and saved['settings']['auth'] == 'none'
    assert saved['configured']['token'] is True
    expect(form).to_be_hidden()
    panel = page.locator('#profile-integrations')
    assignment = panel.get_by_role('row').filter(has_text='Demo owner')
    assignment.locator('select').select_option(f"{saved['id']}/1")
    with page.expect_response(lambda r: r.url.endswith('/bindings') and r.request.method == 'PUT') as binding:
        assignment.get_by_role('button', name='Save', exact=True).click()
    assert binding.value.status == 200, binding.value.text()
    assert native.active('demo', 1, '42').revision == 1
    expect(assignment.get_by_role('button', name='Save', exact=True)).to_be_enabled()
    expect(page.locator('#connection-profile-status')).to_have_text('Connection profile saved.')
    row = page.locator('#connection-profile-table tbody tr')
    row.locator('.admin-actions-toggle').click()
    expect(row.locator('[data-action=test]')).to_have_count(0)
    row.get_by_role('menuitem', name='Edit', exact=True).click()
    expect(form.locator('[name=purpose]')).to_be_disabled()
    expect(form.locator('[name=token]')).to_have_value('')
    expect(form.locator('[data-configured=token]')).to_be_visible()
    form.locator('[name=name]').fill('Native renamed')
    with page.expect_response(lambda r: '/admin/connection-profiles/' in r.url and r.request.method == 'PUT') as update:
        form.locator('[type=submit]').click()
    assert update.value.status == 200, update.value.text()
    assert native.active('demo', 1, '42').revision == 1
    expect(page.locator('body')).not_to_contain_text('synthetic-native-token')


def test_provider_upgrade_replaces_all_cached_profile_assets(logged_in, app, product_url, monkeypatch):
    from app.routes.admin import connection_profiles as routes

    spec = native.Provider('Demo', 'https', 'token',
                           lambda g: {'42': native.Owner('Demo owner', identity='synthetic-owner')},
                           url='https://demo.example.test/send')
    monkeypatch.setitem(native.registry(), 'demo', spec)
    profiles.save(body(), group_id=1, role=1, actor_id=1)
    monkeypatch.setattr(routes, 'check_connection',
                        lambda _: {'status': 'rejected', 'detail': 'English fallback', 'http_status': 405})
    previous = {
        'js/admin/connection_profiles.js': '10.2-4',
        'js/admin/connection_editor.js': '10.2-2',
        'css/connection_profiles.css': '10.2-3',
    }
    old_paths = {name: '/static/' + name + '?v=' + version for name, version in previous.items()}
    old_requests = []
    previous_release = True
    render = routes.render_template
    send_static = app.view_functions['static']

    def render_release(*args, **kwargs):
        html = render(*args, **kwargs)
        if previous_release:
            for name, version in previous.items():
                html = re.sub(r'(' + re.escape(name) + r'\?v=)[^"]+', r'\g<1>' + version, html)
        return html

    def send_release(filename):
        if request.full_path == old_paths.get(filename):
            old_requests.append(request.full_path)
            if filename.endswith('.css'):
                content, mimetype = ':root { --previous-profile-css: old; }', 'text/css'
            else:
                marker = 'previousProfileScript' if filename.endswith('connection_profiles.js') else 'previousEditor'
                content, mimetype = f'window.{marker} = true;', 'application/javascript'
            return app.response_class(content, mimetype=mimetype,
                                      headers={'Cache-Control': 'public, max-age=86400'})
        return send_static(filename=filename)

    monkeypatch.setattr(routes, 'render_template', render_release)
    monkeypatch.setitem(app.view_functions, 'static', send_release)
    page = logged_in
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    for step in (1, 2):
        page.goto(product_url + f'/admin/connections?before-provider-upgrade={step}')
        assert page.evaluate('window.previousProfileScript') is True
        assert page.evaluate('window.previousEditor') is True
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--previous-profile-css')").strip() == 'old'
    assert sorted(old_requests) == sorted(old_paths.values())

    previous_release = False
    page.reload()
    for name in previous:
        selector = f'link[href*="{name}"]' if name.endswith('.css') else f'script[src*="{name}"]'
        attribute = 'href' if name.endswith('.css') else 'src'
        assert page.locator(selector).get_attribute(attribute) != old_paths[name]
    assert page.evaluate('window.previousProfileScript') is None
    assert page.evaluate('window.previousEditor') is None
    assert not page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--previous-profile-css')").strip()
    expect(page.locator('#profile-integrations')).to_contain_text('Demo owner')
    page.locator('#connection-profile-new').click()
    form = page.locator('#connection-profile-form')
    form.locator('[name=purpose]').select_option('demo')
    expect(form.locator('[name=transport]')).to_be_disabled()
    expect(form.locator('[name=url]')).to_have_value(spec.url)
    expect(form.locator('[name=url]')).not_to_be_editable()
    expect(form.locator('[name=token]')).to_be_visible()
    expect(form.locator('[name=auth]')).to_be_hidden()
    page.keyboard.press('Escape')
    row = page.locator('#connection-profile-table tbody tr')
    row.locator('.admin-actions-toggle').click()
    row.get_by_role('menuitem', name='Проверить подключение', exact=True).click()
    expect(page.locator('#connection-profile-status')).to_have_text('Сервер не принял запрос HEAD. (HTTP 405)')

    # The audit receiver uses the shared editor and stylesheet, too.
    page.goto(product_url + '/admin/audit')
    for name in ('js/admin/connection_editor.js', 'css/connection_profiles.css'):
        selector = f'link[href*="{name}"]' if name.endswith('.css') else f'script[src*="{name}"]'
        attribute = 'href' if name.endswith('.css') else 'src'
        assert page.locator(selector).get_attribute(attribute) != old_paths[name]
    page.locator('#audit-receiver-new').click()
    expect(page.locator('#audit-receiver-form [name=transport]')).to_have_value('tcp_tls')
