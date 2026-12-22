"""Exercise the settings accordion, filtering and autosave behavior."""
import os
import threading

import pytest
from playwright.sync_api import expect

from app.modules.db import sql
from app.modules.db.db_model import Setting, UserGroups
from app.modules.roxywi.exception import RoxywiValidationError


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


@pytest.mark.parametrize(('width', 'theme'), [(320, 'dark'), (768, 'light'), (1366, 'light')])
def test_settings_fit_and_filter_localized_labels(logged_in, product_url, width, theme):
    page = logged_in
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.set_viewport_size({'width': width, 'height': 820})
    page.goto(product_url + '/admin#settings')
    main = page.locator('#main-section-head')
    expect(main).to_contain_text('Общие')
    main.press('Enter')
    expect(main).to_have_attribute('aria-expanded', 'true')
    zone = page.locator('#main-settings .select2-selection')
    expect(zone).to_be_visible()
    assert zone.bounding_box()['height'] == page.locator('#session_ttl').bounding_box()['height']
    zone.click()
    results = page.locator('#select2-time_zone-results')
    expect(results).to_be_visible()
    surface = page.locator('#settings-sections').evaluate('el => getComputedStyle(el).backgroundColor')
    expect(results).to_have_css('background-color', surface)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.keyboard.press('Escape')

    search = page.locator('#settings-filter')
    search.fill('временная зона')
    expect(page.locator('.setting-row:visible')).to_have_count(1)
    expect(zone).to_be_visible()
    search.fill('LDAP_PORT')
    expect(page.locator('#ldap_port')).to_be_visible()
    expect(main).to_be_hidden()
    policy = page.locator('#mfa-section-head')
    expect(policy).to_be_hidden()
    search.fill('Политика локальных аккаунтов')
    expect(policy).to_have_attribute('aria-expanded', 'true')
    expect(page.locator('#security-policy .setting-row:visible')).to_have_count(2)
    search.fill('срок настройки')
    expect(page.locator('#mfa-policy-button')).to_be_visible()
    expect(page.locator('#mfa-grace')).to_be_visible()
    expect(page.locator('#policy-warning')).to_be_visible()
    mode = page.locator('#mfa-policy-button').bounding_box()
    grace = page.locator('#mfa-grace').bounding_box()
    assert (mode['x'], mode['width'], mode['height']) == (grace['x'], grace['width'], grace['height'])
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    search.fill('Почта')
    expect(page.locator('#mail_ssl')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    search.fill('Europe/Paris')
    expect(page.locator('#settings-empty')).to_be_visible()
    search.clear()
    expect(policy).to_have_attribute('aria-expanded', 'false')
    expect(zone).to_be_visible()
    expect(page.locator('#ldap_port')).to_be_hidden()


def test_policy_respects_active_search_when_permissions_arrive(logged_in, product_url):
    page = logged_in
    pending = []
    page.route('**/auth/security', lambda route: pending.append(route))
    page.goto(product_url + '/admin#settings')
    expect(page.locator('#main-section-head')).to_be_visible()
    search = page.locator('#settings-filter')
    search.fill('MFA')
    expect(page.locator('#security-policy')).to_be_hidden()
    search.fill('ldap_port')
    assert len(pending) == 1
    pending[0].fulfill(response=pending[0].fetch())
    page.wait_for_function('$.active === 0')
    expect(page.locator('#security-policy')).to_be_hidden()
    search.fill('MFA')
    expect(page.locator('#mfa-policy-button')).to_be_visible()
    expect(page.locator('#settings-empty')).to_be_hidden()


def test_group_admin_settings_reload_and_save(logged_in, product_url, product):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    page = logged_in
    page.goto(product_url + '/admin#settings')
    page.locator('#ldap-section-head').click()
    expect(page.locator('#mail-section-head, #rabbitmq-section-head, #monitoring-section-head, #proxy')).to_have_count(0)
    expect(page.locator('#security-policy, #change_center-section-head')).to_have_count(0)
    with page.expect_response('**/admin/settings/ldap') as saved:
        page.locator('#ldap_port').fill('1636')
        page.locator('#ldap_port').blur()
    assert saved.value.status == 201
    expect(page.locator('#ldap-settings .setting-result:visible')).to_have_text('Saved')
    assert Setting.get(Setting.group_id == 1, Setting.param == 'ldap_port').value == '1636'
    with page.expect_response('**/admin/settings') as loaded:
        page.locator('#settings-refresh').click()
    assert loaded.value.ok
    expect(page.locator('#ldap_port')).to_have_value('1636')
    expect(page.locator('#ldap-settings .setting-result:visible')).to_have_count(0)


def test_settings_retry_and_rollback_failed_saves(logged_in, product_url):
    page = logged_in
    page.route('**/admin/settings', lambda route: route.fulfill(status=503), times=1)
    page.goto(product_url + '/admin#settings')
    expect(page.locator('#settings-status')).to_contain_text('Could not load')
    page.locator('#settings-refresh').click()
    page.locator('#ldap-section-head').click()
    flag = page.locator('#ldap_type')
    initial = flag.is_checked()
    page.route('**/admin/settings/ldap', lambda route: route.fulfill(json={'status': 'failed'}), times=1)
    flag.click()
    expect(page.locator('#ldap-settings .admin-error')).to_contain_text('Could not confirm')
    assert flag.is_checked() == initial
    with page.expect_response('**/admin/settings/ldap') as saved:
        flag.click()
    assert saved.value.request.post_data_json == {'param': 'ldap_type', 'value': str(int(not initial))}
    expect(page.locator('#ldap-settings .setting-result:visible')).to_have_text('Saved')
    page.route('**/admin/settings/ldap', lambda route: route.fulfill(status=500), times=1)
    flag.click()
    expect(page.locator('#ldap-settings .admin-error')).to_be_visible()
    assert flag.is_checked() != initial


def test_refresh_waits_for_pending_saves_and_rejected_timezone_is_restored(logged_in, product_url, monkeypatch):
    page = logged_in
    entered, release = threading.Event(), threading.Event()
    update = sql.update_setting

    def delay_timezone(param, value, group):
        if param == 'time_zone':
            entered.set()
            assert release.wait(10)
            raise RoxywiValidationError('Time zone rejected')
        return update(param, value, group)

    monkeypatch.setattr(sql, 'update_setting', delay_timezone)
    page.goto(product_url + '/admin#settings')
    page.locator('#main-section-head').click()
    refresh = page.locator('#settings-refresh')
    zone = page.locator('#select2-time_zone-container')
    previous = zone.inner_text()
    zone.click()
    page.locator('.select2-search__field:visible').fill('Asia/Tokyo')
    try:
        page.locator('.select2-results__option').filter(has_text='Asia/Tokyo').click()
        assert entered.wait(5)
        expect(refresh).to_be_disabled()
        with page.expect_response('**/admin/settings/main') as saved:
            page.locator('#token_ttl').fill('24')
            page.locator('#token_ttl').blur()
        assert saved.value.status == 201
        expect(page.locator('#token_ttl')).to_be_enabled()
        expect(refresh).to_be_disabled()
    finally:
        release.set()
    expect(page.locator('#main-settings .admin-error')).to_be_visible()
    expect(zone).to_have_text(previous)
    expect(page.locator('#time_zone')).to_have_value(previous)
    expect(refresh).to_be_enabled()
    expect(page.locator('#token_ttl')).to_have_value('24')
