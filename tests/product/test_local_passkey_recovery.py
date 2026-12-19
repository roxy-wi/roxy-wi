"""Normal continuation of passkey recovery with synthetic test identities."""
import pytest
import pyotp
from peewee import OperationalError

from app.modules.authentication import security
from app.modules.db import db_model as m
from tests.product.test_local_passkeys import Authenticator, ORIGIN, PASSWORD, passkey_http
from tests.product.test_local_passkey_audit import last_code

OPERATION = '8a90dc6bbe76767c842a293d56c1e305'


@pytest.mark.parametrize('which', ['limit', 'required', 'origin'])
def test_impossible_management_action_does_not_spend_recovery_code(
        passkey_http, product, app, monkeypatch, which):
    _, code = last_code(product, passkey_http)
    purpose = 'passkeys.register'
    action = {}
    if which == 'limit':
        from app.modules.authentication import passkeys
        credential = m.PasskeyCredential.get()
        original_list = passkeys.list_credentials
        monkeypatch.setattr(passkeys, 'list_credentials',
            lambda user_id, locking=False: [credential] * 10 if locking else original_list(user_id))
    elif which == 'required':
        m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
        purpose = 'passkeys.remove'
        action = {'credential_hash': m.PasskeyCredential.get().credential_hash}
    else:
        monkeypatch.setitem(app.config, 'WEBAUTHN_ORIGINS', ['https://other.roxy.example.test'])
    denied = passkey_http.post('/auth/reauthenticate', json={
        'purpose': purpose, 'password': PASSWORD, 'recovery_code': code, **action,
    })
    assert denied.status_code == 400
    assert 'reauth_token' not in denied.json
    assert passkey_http.get('/auth/security').json['recovery_remaining'] == 1


def test_registration_resumes_without_spending_another_code(app, product, passkey_http, monkeypatch):
    _, code = last_code(product, passkey_http)
    auth_data = {'purpose': 'passkeys.register', 'operation_id': OPERATION}
    authorize = '/auth/reauthenticate'
    proofs = passkey_http.post(authorize, json={**auth_data, 'password': PASSWORD, 'recovery_code': code})
    assert proofs.status_code == 200
    assert passkey_http.get('/auth/security').json['recovery_remaining'] == 0
    proof = proofs.json['reauth_token']
    resume = passkey_http.post(authorize, json={**auth_data, 'resume': True})
    assert resume.status_code == 200 and resume.json['reauth_token'] == proof
    proof_deadline = m.AuthenticationChallenge.get_by_id(security.digest(proof)).expires_at

    opts_data = {'reauth_token': proof, 'operation_id': OPERATION}
    uri = '/security/passkeys/register/options'
    options = passkey_http.post(uri, json=opts_data)
    assert options.status_code == 200
    repeated = passkey_http.post(uri, json=opts_data)
    assert repeated.status_code == 200
    assert options.json['challenge_token'] == repeated.json['challenge_token']
    assert options.json['publicKey'] == repeated.json['publicKey']
    assert passkey_http.post(uri, json={**opts_data, 'operation_id': 'f' * 32}).status_code == 400
    token = options.json['challenge_token']
    assert m.AuthenticationChallenge.get_by_id(security.digest(token)).expires_at <= proof_deadline
    check = '/security/passkeys/register/status'
    status_data = {'challenge_token': token, 'operation_id': OPERATION}
    assert passkey_http.post(check, json=status_data).json == {'completed': False}

    old_cookie = passkey_http.get_cookie('access_token_cookie')
    payload = {'challenge_token': token, 'name': 'Replacement key',
               'credential': Authenticator().registration(options.json)}
    finish = passkey_http.post('/security/passkeys/register/finish', json=payload)
    assert finish.status_code == 200
    assert m.PasskeyCredential.select().count() == 2

    # Discard the finish response's session change and query authoritative
    # completion. The obsolete session is not restored or re-authorized.
    passkey_http.set_cookie(old_cookie.key, old_cookie.value)
    assert passkey_http.get('/auth/security').status_code == 401
    completed = passkey_http.post(check, json=status_data)
    assert completed.json == {'completed': True}
    assert completed.headers['Cache-Control'] == 'no-store'
    assert not completed.headers.getlist('Set-Cookie')
    assert m.AuthenticationChallenge.get_by_id(security.digest(token)).expires_at <= proof_deadline
    another_browser = app.test_client()
    another_browser.environ_base['HTTP_ORIGIN'] = ORIGIN
    assert another_browser.post(check, json=status_data).json == {'completed': False}


@pytest.mark.parametrize('next_step', ['totp', 'passkey'])
def test_pending_enrollment_survives_totp_storage_failure(
        app, passkey_http, monkeypatch, next_step):
    m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    login = client.post('/login', json={'login': 'admin', 'pass': PASSWORD})
    assert login.status_code == 202
    initial = login.json['challenge']
    opts_data = {'challenge': initial, 'operation_id': OPERATION, 'name': 'Enrollment key'}
    options = client.post('/security/passkeys/enrollment/options', json=opts_data)
    assert options.status_code == 200
    assert client.post('/security/passkeys/enrollment/options', json=opts_data).json['challenge_token'] == options.json['challenge_token']
    login_row = m.AuthenticationChallenge.get_by_id(security.digest(initial))
    with monkeypatch.context() as fault:
        original = security.issue_challenge

        def issue(user, purpose, *args, **kwargs):
            if purpose == 'totp:enrollment':
                raise OperationalError('Synthetic storage outage')
            return original(user, purpose, *args, **kwargs)

        fault.setattr(security, 'issue_challenge', issue)
        assert client.post('/auth/enrollment/start', json={'challenge': initial}).status_code == 503
    assert not m.AuthenticationChallenge.get_by_id(security.digest(initial)).used
    if next_step == 'passkey':
        result = client.post('/security/passkeys/enrollment/finish', json={
            'challenge_token': options.json['challenge_token'], 'name': 'Enrollment key',
            'credential': Authenticator().registration(options.json),
        })
    else:
        setup = client.post('/auth/enrollment/start', json={'challenge': initial})
        assert setup.status_code == 200
        setup_row = m.AuthenticationChallenge.get_by_id(security.digest(setup.json['challenge']))
        assert setup_row.expires_at <= login_row.expires_at
        result = client.post('/auth/enrollment/confirm', json={
            'challenge': setup.json['challenge'], 'otp': pyotp.TOTP(setup.json['secret']).now(),
        })
    assert result.status_code == 200
    assert len(result.json['recovery_codes']) == 10
    assert m.PasskeyCredential.select().count() == (next_step == 'passkey')
    assert m.TotpCredential.select().count() == (next_step == 'totp')


def test_enrollment_options_renew_only_inside_original_login_deadline(app, passkey_http, monkeypatch):
    m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    start = client.post('/login', json={'login': 'admin', 'pass': PASSWORD})
    initial = start.json['challenge']
    login_row = m.AuthenticationChallenge.get_by_id(security.digest(initial))
    start_at = login_row.expires_at - 300
    request = {'challenge': initial, 'operation_id': OPERATION}
    url = '/security/passkeys/enrollment/options'
    first = client.post(url, json=request)
    assert first.status_code == 200
    with monkeypatch.context() as clock:
        clock.setattr(security, 'now', lambda: start_at + 122)
        renewed = client.post(url, json=request)
        assert renewed.status_code == 200
        assert renewed.json['publicKey']['challenge'] != first.json['publicKey']['challenge']
        assert m.AuthenticationChallenge.get_by_id(security.digest(initial)).expires_at == login_row.expires_at
        clock.setattr(security, 'now', lambda: start_at + 302)
        assert client.post(url, json=request).status_code == 400
