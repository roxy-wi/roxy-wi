"""Audit rollback through passkey HTTP routes with synthetic authenticators."""
import pytest

from app.modules.authentication import security
from app.modules.db import db_model as m
from tests.product.test_local_passkeys import Authenticator, ORIGIN, PASSWORD, http_register, passkey_http
from tests.product.test_personal_token_audit import audit_on, audit_rows


def inject(fault, event_type, outcome):
    db_cls = type(m.AuditEvent._meta.database)
    original = db_cls.execute_sql
    tracked = []

    def sql(self, stmt, params=None, *args, **kwargs):
        if (stmt.startswith('INSERT INTO "audit_events"') and params and
                event_type in params and outcome in params):
            tracked.append(self.transaction_depth())
            raise RuntimeError('Synthetic audit insert failure')
        return original(self, stmt, params, *args, **kwargs)

    fault.setattr(db_cls, 'execute_sql', sql)
    return tracked


def denied(response):
    assert response.status_code == 503
    assert response.headers['Cache-Control'] == 'no-store'
    assert not {'recovery_codes', 'access_token'}.intersection(response.json)
    assert not any('access_token_cookie=' in cookie for cookie in response.headers.getlist('Set-Cookie'))


def test_registration_audit_failure_preserves_previous_session_and_allows_retry(
        product, passkey_http, audit_on, monkeypatch):
    device = Authenticator()
    opts = passkey_http.post('/security/passkeys/register/options', json={'password': PASSWORD})
    assert opts.status_code == 200
    body = {'challenge_token': opts.json['challenge_token'], 'credential': device.registration(opts.json), 'name': 'Synthetic'}
    url = '/security/passkeys/register/finish'
    with monkeypatch.context() as fault:
        saw = inject(fault, 'request.finished', 'accepted')
        denied(passkey_http.post(url, json=body))
    assert saw == [1]
    assert not m.PasskeyCredential.select().exists() and not m.RecoveryCode.select().exists()
    assert passkey_http.get('/auth/security').status_code == 200
    assert not audit_rows('authentication.passkey.enrolled').exists()
    retry = passkey_http.post(url, json=body)
    assert retry.status_code == 200 and len(retry.json['recovery_codes']) == 10
    assert m.PasskeyCredential.select().count() == 1
    assert audit_rows('authentication.passkey.enrolled').count() == 1


def test_required_enrollment_audit_failure_keeps_challenge_and_rolls_back(
        app, product, passkey_http, audit_on, monkeypatch):
    m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    start = client.post('/login', json={'login': 'admin', 'pass': PASSWORD})
    assert start.status_code == 202
    opts = client.post('/security/passkeys/enrollment/options', json={'challenge': start.json['challenge']})
    assert opts.status_code == 200
    body = {'challenge_token': opts.json['challenge_token'],
            'credential': Authenticator().registration(opts.json), 'name': 'Synthetic'}
    epoch = security.user_epoch(product.admin.user_id)
    url = '/security/passkeys/enrollment/finish'
    with monkeypatch.context() as fault:
        saw = inject(fault, 'authentication.verified', 'succeeded')
        denied(client.post(url, json=body))
    assert saw == [1] and security.user_epoch(product.admin.user_id) == epoch
    assert not m.PasskeyCredential.select().exists() and not m.RecoveryCode.select().exists()
    assert client.get_cookie('access_token_cookie') is None
    response = client.post(url, json=body)
    assert response.status_code == 200 and len(response.json['recovery_codes']) == 10


def test_login_passkey_counter_and_challenge_roll_back_with_external_audit(
        app, product, passkey_http, audit_on, monkeypatch):
    device, _ = http_register(passkey_http)
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    opts = client.post('/security/passkeys/login/options', json={'login': 'admin'})
    assert opts.status_code == 200
    body = {'challenge_token': opts.json['challenge_token'], 'credential': device.assertion(opts.json)}
    prior = m.PasskeyCredential.get().use_revision
    url = '/security/passkeys/login/finish'
    with monkeypatch.context() as fault:
        saw = inject(fault, 'authentication.passkey.login', 'succeeded')
        denied(client.post(url, json=body))
    assert saw == [1] and m.PasskeyCredential.get().use_revision == prior
    assert client.get_cookie('access_token_cookie') is None
    assert client.post(url, json=body).status_code == 200
    assert m.PasskeyCredential.get().use_revision == prior + 1
    assert audit_rows('authentication.passkey.login', 'succeeded').count() == 1


def test_pat_issuance_with_passkey_proof_and_external_audit(product, passkey_http, audit_on):
    from tests.product.test_personal_tokens import URL, api, body
    device, _ = http_register(passkey_http)
    kind = {'purpose': 'personal_token.create'}
    start = passkey_http.post('/security/passkeys/reauth/options', json=kind)
    assert start.status_code == 200
    proof = passkey_http.post('/security/passkeys/reauth/finish', json={
        **kind, 'challenge_token': start.json['challenge_token'], 'credential': device.assertion(start.json),
    })
    assert proof.status_code == 200
    payload = body(reauth_token=proof.json['reauth_token'])
    payload.pop('password')
    issued = passkey_http.post(URL, json=payload)
    assert issued.status_code == 201
    assert api(passkey_http.application, issued.json['access_token']).get('/api/servers').status_code == 200
    assert passkey_http.post(URL, json=payload).status_code == 403
    assert m.PersonalAccessToken.select().count() == 1
    assert audit_rows('auth.personal_token.created', 'succeeded').count() == 1


@pytest.mark.parametrize('api', [False, True])
def test_recovery_login_keeps_code_and_session_if_audit_reserve_runs_out(
        app, product, passkey_http, audit_on, monkeypatch, api):
    _, registered = http_register(passkey_http)
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    if api:
        start = client.post('/api/login', json={'login': 'admin', 'password': PASSWORD})
    else:
        start = client.post('/login', json={'login': 'admin', 'pass': PASSWORD})
    assert start.status_code == 202
    epoch = security.user_epoch(product.admin.user_id)
    monkeypatch.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
    m.AuditState.update(records=199).execute()
    body = {'challenge': start.json['challenge'], 'channel': 'api' if api else 'web',
            'recovery_code': registered['recovery_codes'][0]}
    denied(client.post('/auth/login/complete', json=body))
    assert m.AuditState.get_by_id(1).records == 199
    assert security.user_epoch(product.admin.user_id) == epoch
    assert m.RecoveryCode.select().where(m.RecoveryCode.used_at.is_null()).count() == 10
    assert passkey_http.get('/auth/security').status_code == 200
    m.AuditState.update(records=100).execute()
    response = client.post('/auth/login/complete', json=body)
    assert response.status_code == 200
    assert (bool(response.json.get('access_token')) if api else bool(client.get_cookie('access_token_cookie')))
    assert passkey_http.get('/auth/security').status_code == 401
    assert audit_rows('authentication.recovery.used', 'succeeded').count() == 1


def last_code(product, client):
    device, result = http_register(client)
    codes = result['recovery_codes']
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    assert client.get('/auth/security').json['recovery_remaining'] == 1
    return device, codes[-1]


def issued_proof(client, device, purpose):
    opts = client.post('/security/passkeys/reauth/options', json={'purpose': purpose})
    assert opts.status_code == 200
    return {'challenge_token': opts.json['challenge_token'], 'credential': device.assertion(opts.json),
            'purpose': purpose}


@pytest.mark.parametrize('action,event', [('remove', 'authentication.passkey.removed'),
                                         ('policy', 'authentication.policy.changed')])
def test_sensitive_update_waits_for_audited_response(product, passkey_http, audit_on, monkeypatch, action, event):
    device, _ = http_register(passkey_http)
    url = '/security/passkeys/' + m.PasskeyCredential.get().credential_hash + '/remove' if action == 'remove' else '/auth/policy'
    purpose = 'passkeys.remove' if action == 'remove' else 'policy.update'
    proof = passkey_http.post('/security/passkeys/reauth/finish', json=issued_proof(passkey_http, device, purpose))
    payload = {'reauth_token': proof.json['reauth_token']}
    if action == 'policy':
        payload.update(mode='all', grace_days=2)
    epoch = security.user_epoch(product.admin.user_id)
    sdk_count = m.PasskeyCredential.select().count()
    accepted = audit_rows('request.finished', 'accepted').count()
    with monkeypatch.context() as fault:
        saw = inject(fault, 'request.finished', 'accepted')
        denied(passkey_http.post(url, json=payload))
    assert saw == [1]
    assert m.PasskeyCredential.select().count() == sdk_count
    assert security.user_epoch(product.admin.user_id) == epoch
    assert security.policy().mode == 'off'
    assert passkey_http.get('/auth/security').json['recovery_remaining'] == 10
    assert not audit_rows(event).exists()
    assert passkey_http.post(url, json=payload).status_code == 200
    assert audit_rows(event, 'succeeded').count() == 1
    assert audit_rows('request.finished', 'accepted').count() == accepted + 1
    assert passkey_http.get('/auth/security').status_code == 401
    assert security.user_epoch(product.admin.user_id) == epoch + 1
    assert m.PasskeyCredential.select().count() == (0 if action == 'remove' else 1)
    assert security.policy().mode == ('off' if action == 'remove' else 'all')


@pytest.mark.parametrize('flow', ['reauthenticate', 'registration_code', 'registration_proof',
                                  'regenerate_code', 'regenerate_proof'])
@pytest.mark.parametrize('capacity', [False, True])
def test_sensitive_preparation_does_not_consume_last_credential_on_failure(
        product, passkey_http, audit_on, monkeypatch, flow, capacity):
    _, code = last_code(product, passkey_http)
    payload = {'password': PASSWORD, 'recovery_code': code}
    remaining = 1
    if flow == 'reauthenticate':
        url, field = '/auth/reauthenticate', 'reauth_token'
        payload.update(purpose='passkeys.register')
    elif flow.startswith('registration'):
        url, field = '/security/passkeys/register/options', 'challenge_token'
    else:
        url, field = '/auth/recovery-codes', 'recovery_codes'
    if flow.endswith('_proof'):
        purpose = 'passkeys.register' if flow.startswith('registration') else 'recovery.regenerate'
        proof = passkey_http.post('/auth/reauthenticate', json={**payload, 'purpose': purpose})
        assert proof.status_code == 200
        payload = {'reauth_token': proof.json['reauth_token']}
        remaining = 0
    before = m.AuthenticationChallenge.select().count()
    with monkeypatch.context() as fault:
        if capacity:
            fault.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
            occupancy = m.AuditState.get_by_id(1).records
            m.AuditState.update(records=99 if flow.startswith('regenerate') else 100).execute()
        else:
            saw = inject(fault, 'request.finished', 'accepted')
        failure = passkey_http.post(url, json=payload)
        denied(failure)
        assert field not in failure.json
        if capacity:
            m.AuditState.update(records=occupancy).execute()
        else:
            assert saw == [1]
    assert m.AuthenticationChallenge.select().count() == before
    assert passkey_http.get('/auth/security').json['recovery_remaining'] == remaining
    assert not audit_rows('authentication.recovery.regenerated').exists()
    retry = passkey_http.post(url, json=payload)
    assert retry.status_code == 200 and retry.json[field]
    assert passkey_http.post(url, json=payload).status_code == 400
    if field == 'recovery_codes':
        assert len(set(retry.json[field])) == 10
        assert audit_rows('authentication.recovery.regenerated', 'succeeded').count() == 1


@pytest.mark.parametrize('storage', [False, True])
def test_failed_assertion_write_keeps_challenge_and_discards_proof(
        product, passkey_http, audit_on, monkeypatch, storage):
    from peewee import OperationalError
    from app.modules.db import passkey as db
    device, _ = http_register(passkey_http)
    payload = issued_proof(passkey_http, device, 'passkeys.remove')
    before = m.PasskeyCredential.get().use_revision
    count = m.AuthenticationChallenge.select().count()
    url = '/security/passkeys/reauth/finish'
    with monkeypatch.context() as fault:
        if storage:
            def failed_write(*args, **kwargs):
                raise OperationalError('private database diagnostic')
            fault.setattr(db, 'record_use', failed_write)
        else:
            saw = inject(fault, 'request.finished', 'accepted')
        result = passkey_http.post(url, json=payload)
        denied(result)
        assert 'reauth_token' not in result.json
        assert 'private database diagnostic' not in result.get_data(as_text=True)
        if not storage:
            assert saw == [1]
    assert m.AuthenticationChallenge.select().count() == count
    assert m.PasskeyCredential.get().use_revision == before
    assert passkey_http.post(url, json=payload).status_code == 200
    assert passkey_http.post(url, json=payload).status_code == 400
    assert m.PasskeyCredential.get().use_revision == before + 1


def test_registration_storage_failure_can_retry_same_ceremony(passkey_http, audit_on, monkeypatch):
    from peewee import OperationalError
    from app.modules.db import passkey as db
    opts = passkey_http.post('/security/passkeys/register/options', json={'password': PASSWORD}).json
    body = {'challenge_token': opts['challenge_token'], 'credential': Authenticator().registration(opts), 'name': 'Synthetic'}
    url = '/security/passkeys/register/finish'
    with monkeypatch.context() as fault:
        def failed_write(**values):
            raise OperationalError('private database diagnostic')
        fault.setattr(db, 'create', failed_write)
        result = passkey_http.post(url, json=body)
        denied(result)
        assert 'private database diagnostic' not in result.get_data(as_text=True)
    assert not m.PasskeyCredential.select().exists()
    assert passkey_http.post(url, json=body).status_code == 200
    assert m.PasskeyCredential.select().count() == 1


def test_removing_passkey_keeps_recovery_when_totp_remains(passkey_http, product):
    import importlib.util
    if importlib.util.find_spec('app.modules.authentication.totp') is None:
        pytest.skip('TOTP provider is not installed in the standalone passkey build')
    import pyotp

    device, result = http_register(passkey_http)
    initial = passkey_http.get('/auth/security').json
    assert initial['factors'] == ['passkeys']
    proof = passkey_http.post('/security/passkeys/reauth/finish', json=issued_proof(passkey_http, device, 'totp.setup'))
    setup = passkey_http.post('/auth/totp/setup', json={'reauth_token': proof.json['reauth_token']})
    assert setup.status_code == 200
    otp = pyotp.TOTP(setup.json['secret'])
    confirmation = passkey_http.post('/auth/totp/confirm', json={'challenge': setup.json['challenge'], 'otp': otp.now()})
    assert confirmation.status_code == 200
    passkey_http.environ_base['HTTP_X_CSRF_TOKEN'] = passkey_http.get_cookie('csrf_access_token').value
    before = {row.digest for row in m.RecoveryCode.select()}
    assert len(before) == 10
    m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    proof = passkey_http.post('/security/passkeys/reauth/finish', json=issued_proof(passkey_http, device, 'passkeys.remove'))
    url = '/security/passkeys/' + m.PasskeyCredential.get().credential_hash + '/remove'
    removed = passkey_http.post(url, json={'reauth_token': proof.json['reauth_token']})
    assert removed.status_code == 200
    assert not m.PasskeyCredential.select().exists()
    assert m.TotpCredential.get_or_none(m.TotpCredential.user_id == product.admin.user_id)
    assert {row.digest for row in m.RecoveryCode.select()} == before
    assert passkey_http.get('/auth/security').status_code == 401
    assert len(result['recovery_codes']) == 10  # Initial enrollment generated the expected recovery set.


def test_password_plus_passkey_storage_failure_can_retry(app, passkey_http, audit_on, monkeypatch):
    from peewee import OperationalError
    from app.modules.db import passkey as db
    from app.modules.roxywi import logger

    device, _ = http_register(passkey_http)
    client = app.test_client()
    client.environ_base['HTTP_ORIGIN'] = ORIGIN
    start = client.post('/login', json={'login': 'admin', 'pass': PASSWORD})
    assert start.status_code == 202
    opts = client.post('/security/passkeys/factor/options', json={'login_challenge': start.json['challenge']})
    assert opts.status_code == 200
    payload = {'challenge': opts.json['login_challenge'], 'passkey_challenge': opts.json['challenge_token'],
               'credential': device.assertion(opts.json)}
    prior = m.PasskeyCredential.get().use_revision
    logs = []
    diagnostic = 'synthetic private storage diagnostic'
    url = '/auth/login/complete'
    with monkeypatch.context() as fault:
        def storage_offline(*args, **kwargs):
            raise OperationalError(diagnostic)

        fault.setattr(db, 'record_use', storage_offline)
        fault.setattr(logger, 'error', lambda *args, **kwargs: logs.append((args, kwargs)))
        fault.setattr(logger, 'exception', lambda *args, **kwargs: pytest.fail('Raw exception was logged'))
        response = client.post(url, json=payload)
        denied(response)
        assert response.json['code'] == 'passkey_storage'
        assert diagnostic not in response.get_data(as_text=True)
    assert logs == [(('Passkey storage unavailable',), {'route': 'local_auth.login_complete'})]
    assert m.PasskeyCredential.get().use_revision == prior
    assert client.post(url, json=payload).status_code == 200
    assert m.PasskeyCredential.get().use_revision == prior + 1
