"""Synthetic browser evidence; screenshots never retain setup/recovery secrets."""
import os
from pathlib import Path

import pyotp
import pytest
from playwright.sync_api import expect
from app.modules.authentication import security
from tests.product.test_local_totp import PASSWORD, clock, setup
from tests.product.test_local_totp_audit import fail_audit_insert
from tests.product.test_personal_token_audit import audit_on, audit_rows

pytestmark=[pytest.mark.browser,pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER')!='1',reason='Set ROXYWI_TEST_BROWSER=1')]


@pytest.mark.parametrize('theme',['light','dark'])
def test_totp_enrollment_management_and_login(logged_in,product_url,product,monkeypatch,theme):
    clock=[1893456000]
    monkeypatch.setattr(security,'now',lambda:clock[0])
    page=logged_in
    page.add_init_script("localStorage.setItem('theme', '"+theme+"')")
    page.goto(product_url+'/security')
    expect(page.locator('#totp-status')).to_have_text('Authenticator not configured')
    page.locator('#setup-totp').click()
    dialog=page.locator('.security-reauth')
    expect(dialog).to_be_visible()
    dialog.locator('#reauth-password').fill('TestBootstrapPassword!')
    dialog.locator('..').get_by_role('button',name='Verify',exact=True).click()
    expect(page.locator('#totp-setup')).to_be_visible()
    secret=page.locator('#totp-secret').input_value()
    assert len(secret)==32
    assert page.locator('#totp-qr').get_attribute('src').startswith('data:image/png;base64,')
    page.locator('#totp-confirm-code').fill(pyotp.TOTP(secret).at(clock[0]))
    page.get_by_role('button',name='Confirm authenticator',exact=True).click()
    recovery=page.locator('.security-recovery-dialog')
    expect(recovery).to_be_visible()
    codes=recovery.locator('pre').inner_text().splitlines()
    assert len(codes)==10 and len(codes[0].replace('-',''))==32
    recovery.locator('..').get_by_role('button',name='I saved my recovery codes').click()
    expect(page.locator('#totp-status')).to_have_text('Authenticator enabled')
    assert page.locator('#totp-secret').input_value()==''
    assert page.locator('#totp-qr').get_attribute('src') is None
    assert not page.locator('.security-recovery-dialog').count()
    page.reload()
    expect(page.locator('#recovery-count')).to_have_text('10 unused recovery codes')
    expect(page.locator('#totp-status')).to_have_text('Authenticator enabled')
    page.locator('#nprogress').wait_for(state='detached')
    target=Path('docs/screenshots/local-totp');target.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(target/f'enabled-{theme}.png'))
    # Fresh anonymous browser: password must show the second-factor step.
    page.context.clear_cookies()
    clock[0]+=30
    page.goto(product_url+'/login?next=/security')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    expect(page.locator('#login-verification-code')).to_be_visible()
    assert not any(cookie['name']=='access_token_cookie' for cookie in page.context.cookies())
    page.locator('#login-verification-code').fill(pyotp.TOTP(secret).at(clock[0]))
    page.get_by_role('button',name='Verify and sign in').click()
    page.wait_for_url(product_url+'/security')
    expect(page.locator('#totp-status')).to_have_text('Authenticator enabled')
    # The refreshed CSRF cookie is used for the next protected mutation.
    clock[0]+=30
    page.locator('#regenerate-recovery').click()
    dialog=page.locator('.security-reauth')
    dialog.locator('#reauth-password').fill('TestBootstrapPassword!')
    dialog.locator('#reauth-code').fill(pyotp.TOTP(secret).at(clock[0]))
    dialog.locator('..').get_by_role('button',name='Verify',exact=True).click()
    expect(page.locator('.security-recovery-dialog')).to_be_visible()
    assert page.locator('.security-recovery-dialog pre').inner_text().splitlines()!=codes


def test_required_enrollment_and_login_use_spanish(page, product_url, product, monkeypatch):
    from app.modules.db.db_model import AuthenticationPolicy
    clock = [1893456000]
    monkeypatch.setattr(security, 'now', lambda: clock[0])
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()

    def password_step():
        page.context.clear_cookies()
        page.context.add_cookies([{'name': 'lang', 'value': 'es-ES', 'url': product_url}])
        page.goto(product_url + '/login?next=/security')
        page.locator('#login').fill('admin')
        page.locator('#pass').fill('TestBootstrapPassword!')
        page.locator('#enter').click()

    password_step()
    step = page.locator('#local-auth-step')
    expect(step.get_by_role('status')).to_contain_text('Tu administrador exige')
    expect(step.get_by_role('img')).to_have_attribute('alt', 'Código QR de configuración de la aplicación de autenticación')
    secret = step.locator('[data-setup-secret]').input_value()
    step.get_by_label('Código de verificación').fill(pyotp.TOTP(secret).at(clock[0]))
    step.get_by_role('button', name='Confirmar la aplicación de autenticación').click()
    expect(page.get_by_role('dialog', name='Códigos de recuperación')).to_be_visible()
    page.get_by_role('button', name='He guardado mis códigos de recuperación').click()
    page.wait_for_url(product_url + '/security')
    expect(page.get_by_role('heading', name='Seguridad de la cuenta')).to_be_visible()
    expect(page.get_by_role('link', name='Seguridad de la cuenta')).to_be_visible()
    expect(page.locator('#totp-status')).to_have_text('Aplicación de autenticación activada')

    clock[0] += 30
    password_step()
    expect(step.get_by_role('status')).to_contain_text('Introduce el código')
    step.get_by_label('Código de la aplicación o de recuperación').fill(pyotp.TOTP(secret).at(clock[0]))
    step.get_by_role('button', name='Verificar e iniciar sesión').click()
    page.wait_for_url(product_url + '/security')
    expect(page.locator('#totp-status')).to_have_text('Aplicación de autenticación activada')


def sign_in(page, product_url, clock, secret=None):
    page.goto(product_url + '/login?next=/security')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill(PASSWORD)
    page.locator('#enter').click()
    if secret:
        page.locator('#login-verification-code').fill(pyotp.TOTP(secret).at(clock[0]))
        page.get_by_role('button', name='Подтвердить и войти').click()
    page.wait_for_url(product_url + '/security')
    clock[0] += 30

@pytest.mark.parametrize('path,button,event', [
    ('/auth/totp', '#remove-totp', 'authentication.totp.removed'),
    ('/auth/policy', '#save-mfa-policy', 'authentication.policy.changed'),
    ('/auth/recovery-codes', '#regenerate-recovery', 'authentication.recovery.regenerated'),
])
def test_last_recovery_code_allows_retry_in_russian(
        page, product_url, product_client, product, clock, audit_on, monkeypatch, path, button, event):
    secret, codes = setup(product_client, product, clock)
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    enabled = 'Приложение-аутентификатор включено'
    all_accounts = 'Все локальные аккаунты'
    count = page.locator('#recovery-count')
    dialog = page.locator('.security-reauth')
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])

    sign_in(page, product_url, clock, secret)
    expect(page.locator('#totp-status')).to_have_text(enabled)
    expect(count).to_have_text('Неиспользованные коды восстановления: 1')
    if path == '/auth/policy':
        page.locator('#mfa-policy-button').click()
        page.locator('#mfa-policy-menu').get_by_text(all_accounts, exact=True).click()

    page.locator(button).click()
    dialog.locator('#reauth-password').fill(PASSWORD)
    dialog.locator('#reauth-code').fill(codes[-1])
    with monkeypatch.context() as fault:
        fail_audit_insert(fault, 'request.finished', 'accepted', route=path)
        with page.expect_response(product_url + path) as failed:
            dialog.locator('..').get_by_role('button', name='Проверить', exact=True).click()
        assert failed.value.status == 503
        expect(page.locator('#security-feedback')).to_have_text('Хранилище аудита недоступно. Повторите попытку.')
    expect(page.locator('#totp-status')).to_have_text(enabled)
    expect(count).to_have_text('Неиспользованные коды восстановления: 0')
    assert page.request.get(product_url + '/auth/security').json()['recovery_remaining'] == 0
    assert not audit_rows(event).exists()
    if path == '/auth/policy':
        assert security.policy().mode == 'off'
        expect(page.locator('#mfa-policy-button')).to_contain_text(all_accounts)

    renewed_proofs = []
    page.on('request', lambda req: renewed_proofs.append(req.method) if req.url.endswith('/auth/reauthenticate') else None)
    with page.expect_response(product_url + path) as retried:
        page.locator(button).click()
    assert retried.value.status == 200
    assert not renewed_proofs
    expect(dialog).to_have_count(0)
    if path == '/auth/recovery-codes':
        expect(page.locator('.security-recovery-dialog')).to_be_visible()
        expect(count).to_have_text('Неиспользованные коды восстановления: 10')
    else:
        page.wait_for_url(product_url + '/login')
        sign_in(page, product_url, clock, secret if path == '/auth/policy' else None)
        expect(page.locator('#totp-status')).to_have_text(
            enabled if path == '/auth/policy' else 'Приложение-аутентификатор не настроено')
        expect(page.locator('#mfa-policy-button')).to_contain_text(
            all_accounts if path == '/auth/policy' else 'Необязательно')
    assert audit_rows(event, 'succeeded').count() == 1


def test_last_recovery_code_can_finish_replacement_after_both_audit_failures(
        page, product_url, product_client, product, clock, audit_on, monkeypatch):
    secret, codes = setup(product_client, product, clock)
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': product_url}])
    sign_in(page, product_url, clock, secret)
    page.locator('#setup-totp').click()
    dialog = page.locator('.security-reauth')

    def submit_last_code():
        dialog.locator('#reauth-password').fill(PASSWORD)
        dialog.locator('#reauth-code').fill(codes[-1])
        dialog.locator('..').get_by_role('button', name='Проверить', exact=True).click()

    error = 'Хранилище аудита недоступно. Повторите попытку.'
    with monkeypatch.context() as fault:
        fail_audit_insert(fault, 'request.finished', 'accepted', route='/auth/reauthenticate')
        submit_last_code()
        expect(dialog.get_by_role('alert')).to_have_text(error)
    assert page.request.get(product_url + '/auth/security').json()['recovery_remaining'] == 1

    with monkeypatch.context() as fault:
        fail_audit_insert(fault, 'request.finished', 'accepted', route='/auth/totp/setup')
        submit_last_code()
        expect(page.locator('#security-feedback')).to_have_text(error)
    expect(page.locator('#recovery-count')).to_have_text('Неиспользованные коды восстановления: 0')
    expect(page.locator('#totp-setup')).to_be_hidden()
    page.locator('#setup-totp').click()
    expect(page.locator('#totp-setup')).to_be_visible()
    expect(page.locator('#security-feedback')).to_be_empty()
    replacement = page.locator('#totp-secret').input_value()
    page.locator('#totp-confirm-code').fill(pyotp.TOTP(replacement).at(clock[0]))
    page.locator('#totp-confirm-form button[type=submit]').click()
    expect(page.locator('.security-recovery-dialog')).to_be_visible()
    assert page.request.get(product_url + '/auth/security').json()['recovery_remaining'] == 10
