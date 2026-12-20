import os
from pathlib import Path

import pyotp
import pytest
from playwright.sync_api import expect

from tests.product.test_local_totp import PASSWORD, clock, setup
from tests.product.test_personal_tokens import create

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium',
)]


def verify_creation(page, form):
    """The token editor uses the same step-up prompt as account security."""
    expect(form.locator('input[type=password]')).to_have_count(0)
    form.get_by_role('button', name='Create personal token', exact=True).click()
    dialog = page.locator('.security-reauth')
    expect(dialog.locator('#reauth-code')).to_have_count(0)
    expect(dialog.locator('..').get_by_role('button', name='Use passkey')).to_have_count(0)
    dialog.get_by_label('Current password', exact=True).fill('TestBootstrapPassword!')
    with page.expect_request(lambda r: r.url.endswith('/personal-tokens') and r.method == 'POST') as sent:
        dialog.locator('..').get_by_role('button', name='Verify', exact=True).click()
    assert set(sent.value.post_data_json) == {'name', 'group_id', 'expires_days', 'scopes', 'reauth_token'}


def test_create_once_use_and_revoke_personal_token(logged_in, product_url):
    page = logged_in
    page.add_init_script("""
        Object.defineProperty(navigator, 'clipboard', {value: {
            writeText: async value => {
                window.copiedCurrentToken = value === document.getElementById('personal-token-value').value;
            }
        }});
    """)
    page.goto(product_url+'/user/api-access')
    form = page.locator('#personal-token-form')
    expect(form).to_be_hidden()
    page.locator('#personal-token-new').click()
    expect(form.locator('.token-bound-group')).to_contain_text('Default')
    form.get_by_label('Name', exact=True).fill('CI inventory integration')
    form.locator('[name="scope"][value="inventory.read"]').check(force=True)
    verify_creation(page, form)
    expect(page.locator('#personal-token-status')).to_have_text('Token created. Copy it now.')
    value = page.locator('#personal-token-value')
    token = value.input_value()
    assert token.startswith('eyJ')
    assert token not in page.request.get(product_url+'/user/personal-tokens').text()
    assert token not in page.evaluate('JSON.stringify(window.localStorage)')
    assert token not in page.evaluate('JSON.stringify(window.sessionStorage)')
    page.locator('#personal-token-copy').click()
    expect(page.locator('#personal-token-created [role=status]')).to_have_text('Token copied.')
    assert page.evaluate('window.copiedCurrentToken')
    response = page.request.get(product_url+'/api/servers', headers={'Authorization': 'Bearer '+token})
    assert response.status == 200
    page.get_by_role('button', name='Hide token', exact=True).click()
    expect(value).to_have_value('')
    expect(page.locator('#personal-token-created')).not_to_be_visible()
    page.reload()
    row = page.locator('#personal-token-table tr').filter(has_text='CI inventory integration')
    expect(row).to_contain_text('Active')
    capture = os.environ.get('ROXYWI_CAPTURE_PAT_SCREENSHOTS')
    if capture:
        folder = Path(capture)
        folder.mkdir(parents=True, exist_ok=True)
        expect(page.locator('#nprogress')).to_have_count(0)
        page.screenshot(path=str(folder/'personal-tokens-light.png'))
        page.evaluate("changeTheme('dark')")
        page.wait_for_timeout(300)
        page.screenshot(path=str(folder/'personal-tokens-dark.png'))
    row.get_by_role('button', name='Revoke', exact=True).click()
    page.get_by_role('dialog').get_by_role('button', name='Revoke', exact=True).click()
    expect(row).to_contain_text('Revoked')
    assert page.request.get(product_url+'/api/servers', headers={'Authorization': 'Bearer '+token}).status in {401, 422}
    page.reload()
    expect(page.locator('#personal-token-created')).not_to_be_visible()
    expect(value).to_have_value('')


def test_token_name_is_rendered_as_text_and_no_scope_is_preselected(logged_in, product_url):
    page = logged_in
    page.goto(product_url+'/user/api-access')
    form = page.locator('#personal-token-form')
    page.locator('#personal-token-new').click()
    expect(form.locator('[name="scope"]:checked')).to_have_count(0)
    expect(form.get_by_label('Validity in days (1–365)', exact=True)).to_have_value('90')
    name = '<img src=x onerror=alert(1)>'
    form.get_by_label('Name', exact=True).fill(name)
    form.get_by_role('button', name='Create personal token', exact=True).click()
    expect(form.get_by_role('alert')).to_contain_text('Select at least one')
    form.locator('[name="scope"][value="inventory.read"]').check(force=True)
    verify_creation(page, form)
    expect(page.locator('#personal-token-status')).to_have_text('Token created. Copy it now.')
    expect(page.locator('#personal-token-table')).to_contain_text(name)
    expect(page.locator('#personal-token-table img')).to_have_count(0)
    page.get_by_role('button', name='Hide token', exact=True).click()


def test_cancel_verification_preserves_choices_and_copy_failure_selects_value(logged_in, product_url):
    page = logged_in
    page.add_init_script("""
        Object.defineProperty(navigator, 'clipboard', {value: {
            writeText: async () => { throw new Error('Permission denied'); }
        }});
    """)
    page.goto(product_url + '/user/api-access')
    page.locator('#personal-token-new').click()
    form = page.locator('#personal-token-form')
    form.locator('[name=name]').fill('Metrics')
    form.locator('[value="services.read"]').check()
    form.locator('[type=submit]').click()
    expect(page.locator('.security-reauth')).to_be_visible()
    page.keyboard.press('Escape')
    expect(form).to_be_visible()
    expect(form.locator('[value="services.read"]')).to_be_checked()
    expect(form.locator('[name=name]')).to_have_value('Metrics')
    assert not page.request.get(product_url + '/user/personal-tokens').json()['tokens']
    verify_creation(page, form)
    page.locator('#personal-token-copy').click()
    expect(page.locator('#personal-token-created [role=status]')).to_contain_text('manually')
    value = page.locator('#personal-token-value')
    assert value.evaluate('el => el.selectionStart === 0 && el.selectionEnd === el.value.length && el.value.length > 0')
    page.keyboard.press('Escape')
    expect(value).to_have_value('')
    page.locator('#personal-token-new').click()
    expect(form.locator('[name=name]')).to_have_value('')
    expect(form.locator('input:checked')).to_have_count(0)


def test_token_creation_with_totp_verifies_once(page, product_client, product_url, product, clock):
    secret, _ = setup(product_client, product, clock)
    page.goto(product_url + '/login?next=/user/api-access')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill(PASSWORD)
    page.locator('#enter').click()
    page.locator('#login-verification-code').fill(pyotp.TOTP(secret).at(clock[0]))
    page.get_by_role('button', name='Verify and sign in').click()
    page.wait_for_url(product_url + '/user/api-access')
    clock[0] += 30
    verified = []
    page.on('request', lambda req: verified.append(req.method) if req.url.endswith('/auth/reauthenticate') else None)
    page.locator('#personal-token-new').click()
    form = page.locator('#personal-token-form')
    form.locator('[name=name]').fill('Read inventory')
    form.locator('[value="inventory.read"]').check()
    form.locator('[type=submit]').click()
    dialog = page.locator('.security-reauth')
    expect(dialog.locator('..').get_by_role('button', name='Use passkey')).to_have_count(0)
    dialog.locator('#reauth-password').fill(PASSWORD)
    dialog.locator('#reauth-code').fill(pyotp.TOTP(secret).at(clock[0]))
    dialog.locator('..').get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('#personal-token-created')).to_be_visible()
    expect(page.locator('#reauth-password')).to_have_count(0)
    assert verified == ['POST']
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    expect(page.locator('#personal-token-value')).to_have_value('')


def test_token_editor_without_optional_security_uses_password_once(logged_in, product_url, monkeypatch):
    monkeypatch.setattr('app.modules.api_tokens.service.security_provider', lambda: None)
    page = logged_in
    page.goto(product_url + '/user/api-access')
    page.locator('#personal-token-new').click()
    form = page.locator('#personal-token-form')
    form.locator('[name=name]').fill('Legacy API consumer')
    form.locator('[value="services.read"]').check()
    form.get_by_label('Current password', exact=True).fill(PASSWORD)
    form.locator('[type=submit]').click()
    expect(page.locator('#personal-token-created')).to_be_visible()
    expect(page.locator('.security-reauth')).to_have_count(0)
    expect(form.locator('[name=password]')).to_have_value('')
    page.locator('#personal-token-hide').click()


@pytest.mark.browser_context_args(is_mobile=True, has_touch=True)
def test_phone_disclosure_and_revoke(logged_in, product_client, product_url):
    create(product_client, name='Telemetry' * 12)
    page = logged_in
    page.set_viewport_size({'width': 320, 'height': 700})
    page.goto(product_url + '/user/api-access')
    row = page.locator('#personal-token-table tbody tr')
    expect(row.locator('.token-state')).to_be_visible()
    expect(row.locator('.token-expiry')).to_be_visible()
    expect(row.locator('.token-scopes')).to_be_hidden()
    row.locator('.token-disclosure').tap()
    expect(row.locator('.token-group')).to_have_text('Default')
    expect(row.locator('.token-scopes')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    row.locator('.token-actions button').tap()
    page.get_by_role('dialog').get_by_role('button', name='Revoke', exact=True).tap()
    expect(row.locator('.token-state')).to_have_text('Revoked')
    expect(row.locator('.token-actions button')).to_have_count(0)
    page.locator('#personal-token-new').tap()
    form = page.locator('#personal-token-form')
    expect(form.locator('[type=submit]')).to_be_in_viewport(ratio=1)
    assert form.evaluate('el => el.scrollWidth <= el.clientWidth')
