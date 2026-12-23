"""Browser coverage for navigation and user preference persistence."""
import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import UserGroups
from tests.product.test_personal_tokens import create


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


def test_username_and_settings_navigation(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/user/api-access')
    expect(page.locator('#show-user-settings')).to_have_count(0)
    expect(page.locator('h2 a[href="/security"]')).to_have_count(0)
    page.locator('#show-user-settings-button').click()
    expect(page).to_have_url(product_url + '/user/settings')
    expect(page.locator('.settings-tabs [aria-current]')).to_have_text('General')
    expect(page.locator('#newCurrentGroup option')).to_have_count(1)
    controls = page.locator('#user-settings-form select, #user-settings-form button')
    heights = {control.bounding_box()['height'] for control in controls.all()}
    assert len(heights) == 1 and max(heights) <= 32
    page.locator('.settings-tabs').get_by_text('Security').click()
    expect(page).to_have_url(product_url + '/security')
    expect(page.locator('#account-security')).to_be_visible()
    page.get_by_role('button', name='Change password', exact=True).click()
    dialog = page.locator('#user-change-password-table')
    expect(dialog).to_be_visible()
    dialog.locator('#change-password').fill('discard-on-close')
    page.keyboard.press('Escape')
    expect(dialog).to_be_hidden()
    expect(dialog.locator('#change-password')).to_have_value('')
    page.locator('.settings-tabs').get_by_text('API tokens').click()
    expect(page).to_have_url(product_url + '/user/api-access')
    expect(page.locator('#personal-token-new')).to_be_visible()
    expect(page.locator('#account-security')).to_have_count(0)
    page.locator('.settings-tabs a[href="/security"]').click()
    expect(page.locator('.settings-tabs [aria-current]')).to_have_text('Security')
    page.locator('#app-navigation-search').fill('API tokens')
    page.locator('#menu-user-settings').click()
    expect(page).to_have_url(product_url + '/user/settings')


def test_browser_preferences_save_and_cancel_without_switching_group(logged_in, product_url):
    page = logged_in
    changes = []
    page.on('request', lambda request: changes.append(request.url) if request.method == 'PATCH' else None)
    page.goto(product_url + '/user/settings')
    form = page.locator('#user-settings-form')
    page.locator('#theme_select').select_option('dark')
    page.locator('#lang_select').select_option('ru')
    page.locator('#disable_alerting').uncheck()
    with page.expect_navigation():
        form.locator('[type=submit]').click()
    expect(page.locator('html')).to_have_attribute('lang', 'ru')
    expect(form.locator('[role=status]')).to_have_text('Настройки сохранены.')
    expect(page.locator('link[href*="dark.css"]')).to_have_count(1)
    expect(page.locator('#disable_alerting')).not_to_be_checked()
    page.locator('#theme_select').select_option('light')
    page.locator('#lang_select').select_option('en')
    page.locator('#disable_alerting').check()
    form.locator('[type=reset]').click()
    expect(page.locator('#theme_select')).to_have_value('dark')
    expect(page.locator('#lang_select')).to_have_value('ru')
    expect(page.locator('#disable_alerting')).not_to_be_checked()
    assert not changes


def test_switch_group_applies_to_token_page(logged_in, product, product_url):
    page = logged_in
    UserGroups.create(user_id=product.admin.user_id, user_group_id=2, user_role_id=2)
    page.goto(product_url + '/user/settings')
    group = page.locator('#newCurrentGroup')
    expect(group).to_have_value('1')
    group.select_option(label='Other team')
    with page.expect_response('**/groups/2') as response:
        page.locator('#user-settings-form [type=submit]').click()
    assert response.value.status == 200
    expect(page.locator('#user-settings-form [role=status]')).to_have_text('Settings saved.')
    expect(group).to_have_value('2')
    page.locator('.settings-tabs').get_by_text('API tokens').click()
    expect(page.locator('#personal-token-form')).to_have_attribute('data-group', '2')
    expect(page.locator('.token-bound-group')).to_contain_text('Other team')


def test_failed_switch_preserves_preferences_and_allows_retry(logged_in, product, product_url):
    page = logged_in
    UserGroups.create(user_id=product.admin.user_id, user_group_id=2, user_role_id=2)
    page.goto(product_url + '/user/settings')
    page.route('**/groups/2', lambda route: route.fulfill(status=409, json={'error': 'Group unavailable'}))
    page.locator('#newCurrentGroup').select_option('2')
    page.locator('#lang_select').select_option('ru')
    page.locator('#theme_select').select_option('dark')
    page.locator('#disable_alerting').uncheck()
    form = page.locator('#user-settings-form')
    form.locator('[type=submit]').click()
    expect(form.locator('[role=status]')).to_contain_text('Could not save')
    expect(form.locator('[type=submit]')).to_be_enabled()
    expect(page.locator('#newCurrentGroup')).to_have_value('2')
    page.reload()
    expect(page.locator('#newCurrentGroup')).to_have_value('1')
    expect(page.locator('#theme_select')).to_have_value('light')
    expect(page.locator('#lang_select')).to_have_value('en')
    expect(page.locator('#disable_alerting')).to_be_checked()


@pytest.mark.browser_context_args(is_mobile=True, has_touch=True)
def test_settings_fit_a_small_phone(logged_in, product_url, product_client):
    page = logged_in
    create(product_client, name='Monitoring' * 8)
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.set_viewport_size({'width': 320, 'height': 700})
    page.goto(product_url + '/user/settings')
    for path in ('/user/settings', '/security', '/user/api-access'):
        page.locator(f'.settings-tabs a[href="{path}"]').tap()
        expect(page).to_have_url(product_url + path)
        expect(page.locator('.settings-tabs [aria-current]')).to_be_in_viewport(ratio=1)
        if path == '/user/settings':
            for control in page.locator('#user-settings-form select, .settings-tabs a').all():
                assert control.bounding_box()['height'] >= 44
        if path == '/security':
            page.locator('#account-change-password').tap()
            dialog = page.locator('#user-change-password-table')
            expect(dialog).to_be_visible()
            assert dialog.evaluate('element => element.scrollWidth <= element.clientWidth')
            page.locator('.account-password-dialog .ui-dialog-buttonpane button').last.tap()
            expect(dialog).to_be_hidden()
        if path == '/user/api-access':
            expect(page.locator('#personal-token-table tbody tr')).to_be_visible()
            expect(page.locator('.admin-help')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth') <= 320
