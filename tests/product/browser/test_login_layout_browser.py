"""The password and MFA screens must fit without horizontal scrolling."""
import os

import pyotp
import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import AuthenticationPolicy
from tests.product.test_local_totp import PASSWORD, clock, setup
from tests.security.test_oidc import make_provider

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


def assert_fits(page, *selectors):
    """Check both edges, including negative offsets missed by scrollWidth."""
    width = page.viewport_size['width']
    assert page.evaluate('document.documentElement.scrollWidth') <= width
    for selector in selectors:
        element = page.locator(selector)
        expect(element).to_be_visible()
        box = element.bounding_box()
        assert 0 <= box['x'] and box['x'] + box['width'] <= width + 1, selector


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.browser_context_args(is_mobile=True, has_touch=True)
def test_responsive_password_and_totp(page, product_url, product_client, product, clock, theme):
    secret, _ = setup(product_client, product, clock)
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.set_viewport_size({'width': 390, 'height': 844})
    page.goto(product_url + '/login?next=/security')
    assert_fits(page, '#login-logo', '#login', '#pass', '#enter', '.login-password-toggle')
    toggle = page.locator('.login-password-toggle')
    toggle.tap()
    expect(page.locator('#pass')).to_have_attribute('type', 'text')
    expect(toggle.locator('.login-password-hide-icon')).to_be_visible()
    expect(toggle.locator('.login-password-show-icon')).to_be_hidden()
    toggle.tap()
    expect(page.locator('#pass')).to_have_attribute('type', 'password')
    expect(toggle.locator('.login-password-show-icon')).to_be_visible()
    page.locator('#login').fill('admin')
    page.locator('#pass').fill(PASSWORD)
    page.locator('#enter').click()

    code = page.locator('#login-verification-code')
    expect(code).to_be_visible()
    expect(page.locator('#auth')).to_be_hidden()
    for width, height in ((320, 640), (390, 844), (430, 932), (667, 320), (1366, 768)):
        page.set_viewport_size({'width': width, 'height': height})
        assert_fits(page, '#local-auth-step', '#login-verification-code',
                    '#local-auth-step button[type=submit]', '#local-auth-step a')
    page.set_viewport_size({'width': 390, 'height': 844})
    code.fill('invalid')
    page.locator('#local-auth-step button[type=submit]').click()
    assert_fits(page, '#local-auth-step .security-error', '#login-verification-code')
    code.fill(pyotp.TOTP(secret).at(clock[0]))
    page.locator('#local-auth-step button[type=submit]').click()
    expect(page).to_have_url(product_url + '/security')


def test_narrow_enrollment_with_oidc(page, product_url, product, monkeypatch, clock):
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    monkeypatch.setattr('app.login.is_oidc_available', lambda: True)
    make_provider(label='CompanyIdentityProvider' * 3)
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    page.set_viewport_size({'width': 320, 'height': 640})
    page.goto(product_url + '/login?next=/security')
    assert_fits(page, '#login', '#pass', '#enter', '.oidc-login-button')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill(PASSWORD)
    page.locator('#enter').click()
    expect(page.locator('[data-setup-code]')).to_be_visible()
    expect(page.locator('.oidc-login-button')).to_be_hidden()
    assert_fits(page, '#local-auth-step img', '[data-setup-secret]', '[data-setup-code]',
                '#local-auth-step button[type=submit]')
    secret = page.locator('[data-setup-secret]').input_value()
    page.locator('[data-setup-code]').fill(pyotp.TOTP(secret).at(clock[0]))
    page.locator('#local-auth-step button[type=submit]').click()
    expect(page.locator('.security-recovery-dialog')).to_be_visible()
    # Each recovery code should stay on its own line, even at 320px.
    assert page.locator('.security-recovery').evaluate(r"""element => {
        const lines = element.textContent.split('\n').length;
        const lineHeight = parseFloat(getComputedStyle(element).lineHeight);
        return element.scrollHeight <= Math.ceil(lines * lineHeight);
    }""")
    for width, height in ((320, 640), (640, 320)):
        page.set_viewport_size({'width': width, 'height': height})
        assert_fits(page, '.security-recovery-dialog', '.ui-dialog-buttonpane button')
        expect(page.locator('.ui-dialog-title')).to_be_in_viewport(ratio=1)
        expect(page.locator('.ui-dialog-buttonpane button')).to_be_in_viewport(ratio=1)
    page.locator('.ui-dialog-buttonpane button').click()
    expect(page).to_have_url(product_url + '/security')


def test_narrow_login_error_keeps_retry_timer(page, product_url, product):
    page.clock.install()
    page.set_viewport_size({'width': 320, 'height': 640})
    page.goto(product_url + '/login')
    page.route('**/login', lambda route: route.fulfill(status=401, json={'status': 'failed'}))
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('invalid')
    page.locator('#enter').click()
    expect(page.locator('#wrong-login')).to_be_visible()
    assert_fits(page, '#wrong-login', '#ban_timer')
    expect(page.locator('#enter')).to_be_disabled()
    page.clock.run_for(10_000)
    expect(page.locator('#ban_timer')).to_be_hidden()
    expect(page.locator('#enter')).to_be_enabled()
