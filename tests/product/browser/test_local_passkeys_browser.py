"""Chromium CDP virtual authenticator exercises real browser WebAuthn ceremonies."""
import os

import pytest
from playwright.sync_api import expect
from tests.product.test_personal_token_audit import audit_on

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1 and install Chromium')]


@pytest.fixture
def passkey_browser(page, product_url, app, monkeypatch):
    product_url = product_url.replace('127.0.0.1', 'localhost')
    result = page.request.post(product_url + '/login', data={'login': 'admin', 'pass': 'TestBootstrapPassword!', 'next': '/security/passkeys'})
    assert result.status == 200
    monkeypatch.setitem(app.config, 'WEBAUTHN_RP_ID', 'localhost')
    monkeypatch.setitem(app.config, 'WEBAUTHN_ORIGINS', [product_url])
    session = page.context.new_cdp_session(page)
    session.send('WebAuthn.enable')
    authenticator = session.send('WebAuthn.addVirtualAuthenticator', {'options': {
        'protocol': 'ctap2', 'transport': 'internal', 'hasResidentKey': True,
        'hasUserVerification': True, 'isUserVerified': True, 'automaticPresenceSimulation': True}})
    yield page, product_url, session, authenticator['authenticatorId']
    session.send('WebAuthn.removeVirtualAuthenticator', {'authenticatorId': authenticator['authenticatorId']})


def start_registration(page, name):
    """Name a key in the settings dialog and start verification."""
    page.locator('#passkey-add').click()
    page.locator('#passkey-name').fill(name)
    page.locator('#passkey-submit').click()


@pytest.mark.parametrize('width', [320, 1366])
def test_passkey_name_dialog_validation_and_cancel(passkey_browser, width):
    page, url, _, _ = passkey_browser
    page.set_viewport_size({'width': width, 'height': 800})
    page.goto(url + '/security/passkeys')
    add = page.locator('#passkey-add')
    name = page.get_by_label('Passkey name', exact=True)
    editor = page.get_by_role('dialog', name='Add passkey', exact=True)
    expect(page.locator('.passkeys-table td[colspan]')).to_be_visible()
    expect(name).to_be_hidden()
    add.click()
    expect(editor).to_be_visible()
    expect(name).to_be_focused()
    expect(editor).to_be_in_viewport(ratio=1)
    name.fill('   ')
    name.press('Enter')
    expect(editor.get_by_role('alert')).not_to_be_empty()
    expect(page.locator('.security-reauth')).to_have_count(0)
    name.fill('Unused name')
    editor.get_by_role('button', name='Cancel', exact=True).click()
    expect(editor).to_be_hidden()
    expect(add).to_be_focused()
    add.click()
    expect(name).to_have_value('')
    name.fill('Phone')
    name.press('Enter')
    expect(editor).to_be_hidden()
    expect(page.locator('#reauth-password')).to_be_visible()
    page.get_by_role('button', name='Cancel', exact=True).click()
    expect(add).to_be_enabled()
    expect(page.locator('.passkeys-table td[colspan]')).to_be_visible()


def add_passkey(page, url, name='Work laptop'):
    page.goto(url + '/security/passkeys')
    start_registration(page, name)
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.get_by_role('button', name='Verify', exact=True).click()
    try:
        expect(page.locator('#passkey-recovery')).to_be_visible()
    except AssertionError:
        raise AssertionError('Passkey browser error: ' + page.locator('#passkey-error').inner_text()) from None
    expect(page.locator('#passkey-recovery-codes')).not_to_be_empty()
    page.get_by_role('link', name='I saved my codes').click()
    expect(page.locator('.passkeys-table')).to_contain_text(name)


def test_virtual_authenticator_registration_and_passwordless_login(passkey_browser):
    page, url, session, authenticator_id = passkey_browser
    add_passkey(page, url)
    credentials = session.send('WebAuthn.getCredentials', {'authenticatorId': authenticator_id})['credentials']
    assert len(credentials) == 1
    assert credentials[0]['isResidentCredential'] is True
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.get_by_role('button', name='Sign in with a passkey', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys')
    expect(page.locator('.passkeys-table')).to_contain_text('Work laptop')


def test_password_plus_virtual_passkey_and_safe_removal(passkey_browser):
    page, url, _session, _authenticator_id = passkey_browser
    add_passkey(page, url)
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    expect(page.locator('#local-auth-step')).to_be_visible()
    page.get_by_role('button', name='Use passkey', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys')
    page.get_by_role('button', name='Remove', exact=True).click()
    page.get_by_role('button', name='Use passkey', exact=True).click()
    expect(page).to_have_url(url + '/login')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    expect(page.locator('#local-auth-step')).not_to_be_visible()


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_passkeys_synthetic_screenshots(passkey_browser, theme, tmp_path):
    page, url, _session, _authenticator_id = passkey_browser
    add_passkey(page, url, 'Example work laptop')
    page.evaluate('(theme) => localStorage.setItem("theme", theme)', theme)
    page.reload()
    expect(page.locator('.passkeys-table')).to_contain_text('Example work laptop')
    assert not page.locator('#passkey-recovery-codes').text_content()
    page.locator('#nprogress').wait_for(state='detached')
    page.screenshot(path=str(tmp_path / (theme + '.png')))
    assert (tmp_path / (theme + '.png')).stat().st_size > 0


def test_required_policy_enrolls_with_real_webauthn(passkey_browser):
    from app.modules.db.db_model import AuthenticationPolicy
    page, url, _session, _authenticator_id = passkey_browser
    AuthenticationPolicy.get_or_create(id=1)
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    expect(page.locator('#local-auth-step')).to_be_visible()
    page.once('dialog', lambda dialog: dialog.accept('Required work laptop'))
    page.get_by_role('button', name='Set up a passkey', exact=True).click()
    expect(page.get_by_role('dialog', name='Recovery codes', exact=True)).to_be_visible()
    page.get_by_role('button', name='I saved my recovery codes', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys')
    expect(page.locator('.passkeys-table')).to_contain_text('Required work laptop')


@pytest.mark.parametrize('use_recovery', [False, True])
def test_cancelled_prompt_allows_retry_or_recovery_on_same_screen(passkey_browser, use_recovery):
    page, url, _, _ = passkey_browser
    page.context.add_cookies([{'name': 'lang', 'value': 'ru', 'url': url}])
    page.goto(url + '/security/passkeys')
    expect(page.get_by_role('heading', name='Ключи доступа', exact=True)).to_be_visible()
    page.locator('#passkey-add').click()
    page.get_by_label('Название ключа доступа').fill('Рабочий ноутбук')
    page.get_by_role('dialog').get_by_role('button', name='Добавить ключ доступа').click()
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.get_by_role('button', name='Проверить', exact=True).click()
    expect(page.locator('#passkey-recovery')).to_be_visible()
    code = page.locator('#passkey-recovery-codes').inner_text().splitlines()[-1]
    page.get_by_role('link', name='Я сохранил коды', exact=True).click()
    expect(page.locator('.passkeys-table')).to_contain_text('Рабочий ноутбук')
    page.goto(url + '/login?next=/security/passkeys')
    expect(page.get_by_role('button', name='Войти с ключом доступа')).to_be_visible()
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()

    # Simulate the browser declining the first prompt; the options call and
    # every subsequent credential operation still use the real test server.
    page.evaluate("""() => {
        const get = navigator.credentials.get.bind(navigator.credentials);
        navigator.credentials.get = (...args) => {
            navigator.credentials.get = get;
            return Promise.reject(new DOMException('Cancelled', 'NotAllowedError'));
        };
    }""")
    button = page.get_by_role('button', name='Использовать ключ доступа', exact=True)
    with page.expect_response(url + '/security/passkeys/factor/options') as options:
        button.click()
    assert options.value.status == 200
    expect(page.locator('#local-auth-step .security-error')).to_have_text('Вход с ключом доступа отменён')
    if use_recovery:
        page.get_by_label('Код приложения или код восстановления').fill(code)
        page.get_by_role('button', name='Подтвердить и войти', exact=True).click()
    else:
        button.click()
    expect(page).to_have_url(url + '/security/passkeys')
    page.get_by_role('button', name='Удалить', exact=True).click()
    page.get_by_role('button', name='Использовать ключ доступа', exact=True).click()
    expect(page).to_have_url(url + '/login')


@pytest.mark.parametrize('flow', ['register', 'remove', 'regenerate'])
def test_browser_can_retry_last_recovery_code_action_after_audit_failure(
        passkey_browser, product, audit_on, monkeypatch, flow):
    from app.modules.authentication import security
    page, url, session, authenticator_id = passkey_browser
    page.goto(url + '/security/passkeys')
    start_registration(page, 'First device')
    dialog = page.locator('.security-reauth')
    dialog.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('#passkey-recovery')).to_be_visible()
    codes = page.locator('#passkey-recovery-codes').inner_text().splitlines()
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    page.get_by_role('link', name='I saved my codes', exact=True).click()
    if flow == 'register':
        # The second locally simulated device doesn't have the original key.
        session.send('WebAuthn.clearCredentials', {'authenticatorId': authenticator_id})
        page.locator('#passkey-add').click()
        page.locator('#passkey-name').fill('Second device')
        action = page.locator('#passkey-submit')
        status = page.locator('#passkey-error')
        path = '/security/passkeys/register/options'
    elif flow == 'remove':
        action = page.get_by_role('button', name='Remove', exact=True)
        status = page.locator('#passkey-status')
        path = '/remove'
    else:
        page.goto(url + '/security')
        action = page.locator('#regenerate-recovery')
        status = page.locator('#security-feedback')
        path = '/auth/recovery-codes'
    expect(page.locator('#recovery-count')).to_have_text('1 unused recovery codes')
    action.click()
    dialog.locator('#reauth-password').fill('TestBootstrapPassword!')
    dialog.locator('#reauth-code').fill(codes[-1])
    with monkeypatch.context() as fault:
        from flask import request
        from app.modules.db import db_model as m
        cls = type(m.AuditEvent._meta.database)
        original = cls.execute_sql
        def fail_only_action(self, statement, params=None, *args, **kwargs):
            if (request.path.endswith(path) and statement.startswith('INSERT INTO "audit_events"') and params
                    and 'request.finished' in params and 'accepted' in params):
                raise RuntimeError('Synthetic audit insert failure')
            return original(self, statement, params, *args, **kwargs)
        fault.setattr(cls, 'execute_sql', fail_only_action)
        with page.expect_response(lambda response: response.url.endswith(path)) as failed:
            page.get_by_role('button', name='Verify', exact=True).click()
        assert failed.value.status == 503
        expect(status).to_have_text('Audit storage unavailable; please try again')
    expect(page.locator('#recovery-count')).to_have_text('0 unused recovery codes')
    with page.expect_response(lambda response: response.url.endswith(path)) as retried:
        action.click()
    assert retried.value.status == 200
    expect(dialog).to_have_count(0)
    if flow == 'register':
        expect(page.locator('.passkeys-table')).to_contain_text('Second device')
    elif flow == 'remove':
        expect(page).to_have_url(url + '/login')
    else:
        expect(page.locator('.security-recovery-dialog')).to_be_visible()
        expect(page.locator('#recovery-count')).to_have_text('10 unused recovery codes')


def cancel_next_creation(page):
    page.evaluate("""() => {
        const create = navigator.credentials.create.bind(navigator.credentials);
        navigator.credentials.create = (...args) => {
            navigator.credentials.create = create;
            return Promise.reject(new DOMException('Cancelled', 'NotAllowedError'));
        };
    }""")


@pytest.mark.parametrize('next_step', ['passkey', 'totp', 'retry_finish'])
def test_required_setup_can_continue(passkey_browser, audit_on, monkeypatch, next_step):
    import pyotp
    from app.modules.db.db_model import AuthenticationPolicy
    from tests.product.test_local_passkey_audit import inject

    page, url, cdp, authenticator = passkey_browser
    AuthenticationPolicy.get_or_create(id=1)
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    start = page.get_by_role('button', name='Set up a passkey', exact=True)
    expect(start).to_be_visible()
    page.once('dialog', lambda dialog: dialog.accept('Required laptop'))
    if next_step == 'retry_finish':
        with monkeypatch.context() as fault:
            inject(fault, 'authentication.verified', 'succeeded')
            with page.expect_response(url + '/security/passkeys/enrollment/finish') as response:
                start.click()
            assert response.value.status == 503
        expect(start).to_be_enabled()
        start.click()
    else:
        cancel_next_creation(page)
        with page.expect_response(url + '/security/passkeys/enrollment/options') as response:
            start.click()
        assert response.value.status == 200
        expect(page.locator('#local-auth-step .security-error')).not_to_be_empty()
        if next_step == 'passkey':
            start.click()
        else:
            page.get_by_role('button', name='Set up authenticator', exact=True).click()
            secret = page.locator('[data-setup-secret]').input_value()
            page.locator('[data-setup-code]').fill(pyotp.TOTP(secret).now())
            page.get_by_role('button', name='Confirm authenticator', exact=True).click()
    expect(page.get_by_role('dialog', name='Recovery codes', exact=True)).to_be_visible()
    credentials = cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials']
    assert len(credentials) == (0 if next_step == 'totp' else 1)
    page.get_by_role('button', name='I saved my recovery codes', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys')


def prepare_replacement(passkey_browser, product):
    """Leave one recovery code and no credentials on the test device."""
    from app.modules.authentication import security

    page, url, cdp, authenticator = passkey_browser
    # Enable interception before navigation. Switching it on mid-load can stall
    # Chromium's pending requests when leaving the recovery codes screen.
    page.route('**/*', lambda route: route.fallback())
    page.goto(url + '/security/passkeys')
    start_registration(page, 'Original key')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('#passkey-recovery-codes')).not_to_be_empty()
    codes = page.locator('#passkey-recovery-codes').inner_text().splitlines()
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    page.get_by_role('link', name='I saved my codes', exact=True).click()
    cdp.send('WebAuthn.clearCredentials', {'authenticatorId': authenticator})
    expect(page.locator('.passkeys-table')).to_contain_text('Original key')
    expect(page.locator('#recovery-count')).to_have_text('1 unused recovery codes')
    return codes[-1]


def test_cancelled_replacement_keeps_authorized_ceremony(passkey_browser, product):
    page, _, _, _ = passkey_browser
    last_code = prepare_replacement(passkey_browser, product)

    cancel_next_creation(page)
    start_registration(page, 'Replacement key')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.locator('#reauth-code').fill(last_code)
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('#passkey-error')).not_to_be_empty()
    expect(page.locator('#recovery-count')).to_have_text('0 unused recovery codes')
    page.locator('#passkey-submit').click()
    expect(page.locator('.passkeys-table')).to_contain_text('Replacement key')
    expect(page.locator('.security-reauth')).to_have_count(0)


def test_remove_disabled_when_passkeys_are_unavailable(passkey_browser, app, monkeypatch):
    page, url, _, _ = passkey_browser
    add_passkey(page, url)
    monkeypatch.setitem(app.config, 'WEBAUTHN_ORIGINS', [])
    page.reload()
    expect(page.locator('.passkeys-table')).to_contain_text('Work laptop')
    expect(page.locator('.passkeys-panel .alert-warning')).to_be_visible()
    expect(page.get_by_role('button', name='Remove', exact=True)).to_be_disabled()


@pytest.mark.parametrize('point', ['after_verify', 'temporary_device', 'before_options', 'after_options', 'before_finish', 'after_finish'])
def test_browser_completes_same_recovery_after_interruption(passkey_browser, product, point):
    from app.modules.db.db_model import PasskeyCredential

    page, url, cdp, authenticator = passkey_browser
    last_code = prepare_replacement(passkey_browser, product)
    endpoint = url + ('/auth/reauthenticate' if point == 'after_verify' else
                      '/security/passkeys/register/' + point.split('_')[-1])

    def disconnect(route):
        if point.startswith('after_'):
            response = route.fetch()
            assert response.status == 200
        route.abort()

    if point == 'temporary_device':
        page.evaluate("""() => {
            const create = navigator.credentials.create.bind(navigator.credentials);
            navigator.credentials.create = (...args) => {
                navigator.credentials.create = create;
                return Promise.reject(new DOMException('Device temporarily unavailable', 'UnknownError'));
            };
        }""")
    else:
        page.route(endpoint, disconnect, times=1)
    start_registration(page, 'Replacement')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.locator('#reauth-code').fill(last_code)
    page.get_by_role('button', name='Verify', exact=True).click()
    if point not in ('after_verify', 'after_finish'):
        expect(page.locator('#passkey-error')).not_to_be_empty()
        expect(page.locator('#recovery-count')).to_have_text('0 unused recovery codes')
        if point == 'before_finish':
            expect(page.locator('#passkey-name')).not_to_be_editable()
        page.locator('#passkey-submit').click()
    if point == 'after_finish':
        # The response headers may or may not have reached the browser. The
        # authoritative receipt must distinguish either case from a failed save.
        page.wait_for_function("""() =>
            document.querySelector('.passkeys-table')?.textContent.includes('Replacement') ||
            document.querySelector('#passkey-status')?.textContent.includes('Your passkey was saved')""")
    else:
        expect(page.locator('.passkeys-table')).to_contain_text('Replacement')
    assert PasskeyCredential.select().count() == 2
    assert len(cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials']) == 1


def test_verification_dialog_keeps_inflight_approval(passkey_browser):
    page, url, _, _ = passkey_browser
    page.goto(url + '/security/passkeys')
    start_registration(page, 'Laptop')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.evaluate("""() => {
        const original = window.jQuery.ajax;
        window.jQuery.ajax = settings => {
            const result = original(settings);
            if (settings.url !== '/auth/reauthenticate') return result;
            const pending = window.jQuery.Deferred();
            result.then(data => {window.releaseApproval = () => pending.resolve(data);}, pending.reject);
            return pending.promise();
        };
    }""")
    with page.expect_response(url + '/auth/reauthenticate') as response:
        page.get_by_role('button', name='Verify', exact=True).click()
    assert response.value.status == 200
    expect(page.get_by_role('button', name='Verify', exact=True)).to_be_disabled()
    expect(page.get_by_role('button', name='Cancel', exact=True)).to_be_disabled()
    page.keyboard.press('Escape')
    expect(page.locator('.security-reauth')).to_be_visible()
    page.wait_for_function('typeof window.releaseApproval === "function"')
    page.evaluate('window.releaseApproval()')
    expect(page.locator('#passkey-recovery-codes')).not_to_be_empty()


def test_required_setup_name_can_be_corrected(passkey_browser):
    from app.modules.db.db_model import AuthenticationPolicy
    page, url, cdp, authenticator = passkey_browser
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    action = page.get_by_role('button', name='Set up a passkey', exact=True)
    expect(action).to_be_visible()
    expect(page.locator('#passkey-login')).not_to_be_visible()
    page.once('dialog', lambda dialog: dialog.accept('x' * 81))
    action.click()
    expect(page.locator('#local-auth-step .security-error')).to_contain_text('at most 80')
    assert cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials'] == []
    page.once('dialog', lambda dialog: dialog.accept('x' * 80))
    action.click()
    expect(page.get_by_role('dialog', name='Recovery codes', exact=True)).to_be_visible()


def test_required_key_and_unapproved_address_explain_unavailable_actions(passkey_browser, app, monkeypatch):
    from app.modules.db.db_model import AuthenticationPolicy
    page, url, _, _ = passkey_browser
    add_passkey(page, url)
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.reload()
    expect(page.get_by_role('button', name='Remove', exact=True)).to_be_disabled()
    expect(page.locator('.passkeys-panel')).to_contain_text('requires a sign-in factor')
    monkeypatch.setitem(app.config, 'WEBAUTHN_ORIGINS', ['https://other.localhost'])
    page.reload()
    expect(page.locator('#passkey-add')).to_be_disabled()
    expect(page.get_by_role('button', name='Remove', exact=True)).to_be_disabled()
    expect(page.locator('.passkeys-panel .alert-warning')).to_contain_text('unavailable at this address')


def test_passkey_cap_is_explained_before_verification(passkey_browser):
    from app.modules.db.db_model import PasskeyCredential
    page, url, _, _ = passkey_browser
    add_passkey(page, url)
    original = PasskeyCredential.select().dicts().get()
    for i in range(9):
        PasskeyCredential.create(**{**original, 'name': f'Synthetic key {i + 2}',
                                    'credential_hash': f'{i + 1:064x}', 'credential_id': f'key-{i + 2}'})
    page.reload()
    expect(page.locator('.passkeys-table tbody tr')).to_have_count(10)
    expect(page.locator('#passkey-add')).to_be_disabled()
    expect(page.locator('.passkeys-panel')).to_contain_text('You already have ten passkeys')
    expect(page.locator('.security-reauth')).to_have_count(0)


@pytest.mark.parametrize('point,status', [('before', 502), ('after', 500), ('after', 502), ('after', 504)])
def test_approved_replacement_survives_gateway_failure(passkey_browser, product, point, status):
    from app.modules.db.db_model import PasskeyCredential

    page, url, cdp, authenticator = passkey_browser
    last_code = prepare_replacement(passkey_browser, product)

    def fault(route):
        if point == 'after':
            assert route.fetch().status == 200
        route.fulfill(status=status, body='Temporary gateway failure')

    page.route(url + '/security/passkeys/register/options', fault, times=1)
    start_registration(page, 'Replacement')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.locator('#reauth-code').fill(last_code)
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('#passkey-error')).not_to_be_empty()
    assert page.request.get(url + '/auth/security').json()['recovery_remaining'] == 0
    expect(page.locator('#recovery-count')).to_have_text('0 unused recovery codes')
    page.locator('#passkey-submit').click()
    expect(page.locator('.passkeys-table')).to_contain_text('Replacement')
    expect(page.locator('.security-reauth')).to_have_count(0)
    assert PasskeyCredential.select().count() == 2
    assert len(cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials']) == 1


@pytest.mark.parametrize('retry', ['totp', 'passkey'])
def test_browser_recovers_committed_totp_start_after_lost_reply(passkey_browser, retry):
    import pyotp
    from app.modules.db.db_model import AuthenticationPolicy, PasskeyCredential, TotpCredential
    page, url, cdp, authenticator = passkey_browser
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    passkey = page.get_by_role('button', name='Set up a passkey', exact=True)
    totp = page.get_by_role('button', name='Set up authenticator', exact=True)
    page.once('dialog', lambda dialog: dialog.accept('Canceled device'))
    cancel_next_creation(page)
    passkey.click()
    expect(page.locator('#local-auth-step .security-error')).not_to_be_empty()
    issued = []

    def lost_reply(route):
        result = route.fetch()
        assert result.status == 200
        issued.append(result.json()['secret'])
        route.abort()

    endpoint = url + '/auth/enrollment/start'
    page.route(endpoint, lost_reply, times=1)
    totp.click()
    expect(totp).to_be_enabled()
    expect(page.locator('#local-auth-step .security-error')).not_to_be_empty()
    with page.expect_response(endpoint) as response:
        (totp if retry == 'totp' else passkey).click()
    assert response.value.status == 200
    secret = page.locator('[data-setup-secret]').input_value()
    assert issued == [secret]
    assert cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials'] == []
    page.locator('[data-setup-code]').fill(pyotp.TOTP(secret).now())
    page.get_by_role('button', name='Confirm authenticator', exact=True).click()
    expect(page.get_by_role('dialog', name='Recovery codes', exact=True)).to_be_visible()
    assert TotpCredential.select().count() == 1
    assert not PasskeyCredential.select().exists()


@pytest.mark.parametrize('count_available', [True, False])
def test_uncertain_verification_refreshes_or_clears_recovery_count(passkey_browser, product, count_available):
    page, url, _, _ = passkey_browser
    last_code = prepare_replacement(passkey_browser, product)
    start_registration(page, 'Replacement')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.locator('#reauth-code').fill(last_code)
    endpoint = url + '/auth/reauthenticate'
    requests = []

    def gateway(route):
        payload = route.request.post_data_json
        requests.append(payload['operation_id'])
        if not payload.get('resume'):
            assert route.fetch().status == 200
            if not count_available:
                page.route(url + '/auth/security', lambda route: route.abort(), times=1)
        route.fulfill(status=504, body='Gateway timeout')

    page.route(endpoint, gateway)
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('.security-reauth .security-error')).not_to_be_empty()
    expect(page.locator('#recovery-count')).to_have_text('0 unused recovery codes' if count_available else '')
    assert len(requests) == 2 and requests[0] == requests[1]
    page.unroute(endpoint)
    page.get_by_role('button', name='Verify', exact=True).click()
    expect(page.locator('.passkeys-table')).to_contain_text('Replacement')


def test_lost_first_registration_body_shows_regeneration_action(passkey_browser):
    page, url, _, _ = passkey_browser
    page.goto(url + '/security/passkeys')

    def truncated_reply(route):
        result = route.fetch()
        assert result.status == 200
        page.route(url + '/auth/security', lambda probe: probe.fulfill(status=503), times=1)
        route.fulfill(response=result, body='{')

    page.route(url + '/security/passkeys/register/finish', truncated_reply, times=1)
    start_registration(page, 'First passkey')
    page.locator('#reauth-password').fill('TestBootstrapPassword!')
    page.get_by_role('button', name='Verify', exact=True).click()
    notice = page.locator('#passkey-recovery-notice')
    expect(notice).to_contain_text('Your first recovery codes were not displayed')
    expect(page.locator('#recovery-count')).to_have_text('10 unused recovery codes')
    expect(page.locator('#passkey-recovery-codes')).to_be_empty()
    expect(notice.get_by_role('link')).to_have_attribute('href', '/security#regenerate-recovery')
    page.reload()
    expect(notice).to_be_visible()
    notice.get_by_role('link').click()
    page.locator('#regenerate-recovery').click()
    page.get_by_role('button', name='Cancel', exact=True).click()
    page.go_back()
    expect(notice).to_be_visible()


@pytest.mark.parametrize('cancelled_first', [False, True])
def test_passkey_choice_survives_totp_request_that_never_arrived(passkey_browser, cancelled_first):
    from app.modules.db.db_model import AuthenticationPolicy, PasskeyCredential, TotpCredential
    page, url, cdp, authenticator = passkey_browser
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    passkey = page.get_by_role('button', name='Set up a passkey', exact=True)
    totp = page.get_by_role('button', name='Set up authenticator', exact=True)
    if cancelled_first:
        page.once('dialog', lambda dialog: dialog.accept('Required laptop'))
        cancel_next_creation(page)
        passkey.click()
        expect(page.locator('#local-auth-step .security-error')).not_to_be_empty()
    endpoint = url + '/auth/enrollment/start'
    page.route(endpoint, lambda route: route.fulfill(status=502, body='Gateway error'), times=1)
    totp.click()
    expect(totp).to_be_enabled()
    expect(page.locator('#local-auth-step .security-error')).not_to_be_empty()
    if not cancelled_first:
        page.once('dialog', lambda dialog: dialog.accept('Required laptop'))
    with page.expect_response(endpoint) as response:
        passkey.click()
    assert response.value.json() == {'status': 'not_started'}
    expect(page.get_by_role('dialog', name='Recovery codes', exact=True)).to_be_visible()
    page.get_by_role('button', name='I saved my recovery codes', exact=True).click()
    expect(page.locator('.passkeys-table')).to_contain_text('Required laptop')
    assert PasskeyCredential.select().count() == 1
    assert not TotpCredential.select().exists()
    assert len(cdp.send('WebAuthn.getCredentials', {'authenticatorId': authenticator})['credentials']) == 1


@pytest.mark.parametrize('probe_failure', [False, True])
def test_mandatory_enrollment_missing_codes_persist_after_reload(passkey_browser, probe_failure):
    from app.modules.db.db_model import AuthenticationPolicy
    page, url, _, _ = passkey_browser
    AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    page.context.clear_cookies()
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()

    def truncated_reply(route):
        result = route.fetch()
        assert result.status == 200
        route.fulfill(response=result, body='{')

    page.route(url + '/security/passkeys/enrollment/finish', truncated_reply, times=1)
    if probe_failure:
        page.route(url + '/auth/security', lambda route: route.fulfill(status=503), times=1)
    page.once('dialog', lambda dialog: dialog.accept('Required key'))
    page.get_by_role('button', name='Set up a passkey', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys#recovery-codes-not-shown')
    notice = page.locator('#passkey-recovery-notice')
    expect(notice).to_be_visible()
    expect(page.locator('#recovery-count')).to_have_text('10 unused recovery codes')
    expect(page.locator('#passkey-recovery-codes')).to_be_empty()
    page.reload()
    expect(notice).to_be_visible()
    notice.get_by_role('link').click()
    expect(page.locator('#regenerate-recovery')).to_be_visible()
    page.locator('#regenerate-recovery').click()
    page.get_by_role('button', name='Use passkey', exact=True).click()
    dialog = page.get_by_role('dialog', name='Recovery codes', exact=True)
    expect(dialog).to_be_visible()
    assert len(dialog.locator('pre').inner_text().splitlines()) == 10
    page.get_by_role('button', name='I saved my recovery codes', exact=True).click()
    page.go_back()
    expect(page).to_have_url(url + '/security/passkeys')
    expect(notice).to_have_count(0)
    page.reload()
    expect(page.locator('.passkeys-table')).to_contain_text('Required key')
    expect(notice).to_have_count(0)


@pytest.mark.parametrize('locale', ['en', 'ru'])
@pytest.mark.parametrize('width', [320, 390, 701, 1024, 1366])
def test_registered_passkey_is_readable(passkey_browser, locale, width):
    page, url, _, _ = passkey_browser
    name = 'Work laptop' if width < 700 else 'A' * 80
    add_passkey(page, url, name)
    page.context.add_cookies([{'name': 'lang', 'value': locale, 'url': url}])
    page.set_viewport_size({'width': width, 'height': 850})
    page.reload()
    table = page.locator('.passkeys-table')
    expect(table).to_contain_text(name)
    expect(page.locator('.settings-tabs [aria-current]')).to_have_attribute('href', '/security')
    expect(page.locator('#menu-user-settings.menu-active')).to_have_count(1)
    labels = table.locator('td[data-label]')
    expect(labels).to_have_count(2)
    for cell in labels.all():
        label = cell.evaluate("el => getComputedStyle(el, '::before').content")
        if width <= 1080:
            assert cell.get_attribute('data-label') in label
        else:
            assert label == 'none'
    button = page.get_by_role('button', name='Remove' if locale == 'en' else 'Удалить', exact=True)
    expect(button).to_be_visible()
    assert button.evaluate("""el => {
        const range = document.createRange(); range.selectNodeContents(el);
        return range.getClientRects().length === 1 && el.scrollWidth <= el.clientWidth;
    }""")
    cells = table.locator('tbody td')
    assert cells.evaluate_all('cells => cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1)')
    assert table.evaluate('el => el.getBoundingClientRect().right <= innerWidth + 1')

def test_passkey_actions_wait_for_initialization(passkey_browser, app, monkeypatch):
    from threading import Event

    page, url, _, _ = passkey_browser
    add_passkey(page, url)
    page.goto(url + '/login?next=/security/passkeys')
    page.locator('#login').fill('admin')
    page.locator('#pass').fill('TestBootstrapPassword!')
    page.locator('#enter').click()
    expect(page.locator('#local-auth-step')).to_be_visible()

    requested, release = Event(), Event()
    original = app.wsgi_app

    def delay_deferred_script(environ, start_response):
        if environ['PATH_INFO'] == '/static/js/ion.sound.min.js':
            requested.set()
            release.wait(25)
        return original(environ, start_response)

    monkeypatch.setattr(app, 'wsgi_app', delay_deferred_script)
    page.get_by_role('button', name='Use passkey', exact=True).click()
    expect(page).to_have_url(url + '/security/passkeys')
    remove = page.get_by_role('button', name='Remove', exact=True)
    add = page.locator('#passkey-add')
    try:
        assert requested.wait(5), 'deferred script was not requested'
        expect(remove).to_be_visible()
        expect(add).to_be_visible()
        # The controls are visible before DOMContentLoaded, but must not accept
        # input until their listeners have been attached.
        expect(remove).to_be_disabled(timeout=1000)
        expect(add).to_be_disabled(timeout=1000)
    finally:
        release.set()

    page.wait_for_load_state('domcontentloaded')
    expect(remove).to_be_enabled()
    expect(add).to_be_enabled()
    add.click()
    expect(page.get_by_role('dialog', name='Add passkey')).to_be_visible()
    page.get_by_role('button', name='Cancel', exact=True).click()
    with page.expect_response(url + '/security/passkeys/management/check') as response:
        remove.click()
    assert response.value.status == 200
    page.get_by_role('button', name='Use passkey', exact=True).click()
    expect(page).to_have_url(url + '/login')
