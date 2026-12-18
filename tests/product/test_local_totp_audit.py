"""Exercise rollback through real HTTP audit hooks with only synthetic accounts."""
import sqlite3

import pyotp
import pytest
from flask import request

from app.modules.audit import events
from app.modules.authentication import security, totp
from app.modules.db import db_model as m
from app.modules.server.ssh import decrypt_password
from tests.product.test_local_totp import PASSWORD, clock, complete, login, setup
from tests.product.test_personal_token_audit import audit_on, audit_rows


def fail_audit_insert(fault, event_type, outcome, *, route=None):
    database_class = type(m.AuditEvent._meta.database)
    original = database_class.execute_sql
    seen = []

    def sql(self, statement, params=None, *args, **kwargs):
        if (statement.startswith('INSERT INTO "audit_events"') and params and
                event_type in params and outcome in params and (route is None or request.path == route)):
            seen.append(self.transaction_depth())
            raise RuntimeError('Synthetic audit insert failure')
        return original(self, statement, params, *args, **kwargs)

    fault.setattr(database_class, 'execute_sql', sql)
    return seen


def assert_no_credential(response):
    assert response.status_code == 503
    assert response.headers['Cache-Control'] == 'no-store'
    assert not {'recovery_codes', 'access_token', 'challenge', 'secret', 'qr', 'reauth_token'}.intersection(response.json)
    assert not any('access_token_cookie=' in cookie for cookie in response.headers.getlist('Set-Cookie'))


def digests():
    return {row.digest for row in m.RecoveryCode.select()}


def test_confirm_rolls_back_if_successful_http_result_cannot_be_recorded(
        product_client, product, clock, audit_on, monkeypatch):
    prepared = product_client.post('/auth/totp/setup', json={'password': PASSWORD})
    assert prepared.status_code == 200
    data = prepared.json
    body = {'challenge': data['challenge'], 'otp': pyotp.TOTP(data['secret']).at(clock[0])}
    with monkeypatch.context() as fault:
        seen = fail_audit_insert(fault, 'request.finished', 'accepted')
        assert_no_credential(product_client.post('/auth/totp/confirm', json=body))
    assert seen == [1]
    assert not totp.has_factor(product.admin.user_id)
    assert not digests()
    assert product_client.get('/auth/security').status_code == 200
    assert audit_rows('authentication.totp.enrolled').count() == 0
    result = product_client.post('/auth/totp/confirm', json=body)
    assert result.status_code == 200
    assert len(result.json['recovery_codes']) == 10
    assert audit_rows('authentication.totp.enrolled').count() == 1
    assert audit_rows('request.finished', 'denied').count() == 1


def test_regeneration_rolls_back_and_retry_replaces_previous_codes(
        product_client, product, clock, audit_on, monkeypatch):
    secret, _ = setup(product_client, product, clock)
    before = digests()
    payload = lambda: {'password': PASSWORD, 'otp': pyotp.TOTP(secret).at(clock[0])}
    with monkeypatch.context() as fault:
        seen = fail_audit_insert(fault, 'request.finished', 'accepted')
        assert_no_credential(product_client.post('/auth/recovery-codes', json=payload()))
    assert seen == [1]
    assert digests() == before and len(before) == 10
    assert product_client.get('/auth/security').status_code == 200
    assert not audit_rows('authentication.recovery.regenerated').exists()
    result = product_client.post('/auth/recovery-codes', json=payload())
    assert result.status_code == 200
    assert len(result.json['recovery_codes']) == 10
    assert len(digests()) == 10 and not before.intersection(digests())
    assert audit_rows('authentication.recovery.regenerated').count() == 1


@pytest.mark.parametrize('credential', ['recovery_code', 'reauth_token'])
@pytest.mark.parametrize('failure', ['capacity', 'completion'])
def test_regeneration_preserves_one_use_authorization_until_audited_success(
        product_client, product, clock, audit_on, monkeypatch, credential, failure):
    _, codes = setup(product_client, product, clock)
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    payload = {'password': PASSWORD, 'recovery_code': codes[-1]}
    if credential == 'reauth_token':
        issued = product_client.post('/auth/reauthenticate', json={**payload, 'purpose': 'recovery.regenerate'})
        assert issued.status_code == 200
        payload = {'reauth_token': issued.json['reauth_token']}
    before = digests()
    remaining = product_client.get('/auth/security').json['recovery_remaining']
    assert remaining == (1 if credential == 'recovery_code' else 0)

    path = '/auth/recovery-codes'
    with monkeypatch.context() as fault:
        if failure == 'capacity':
            fault.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
            occupancy = m.AuditState.get_by_id(1).records
            m.AuditState.update(records=99).execute()
        else:
            seen = fail_audit_insert(fault, 'request.finished', 'accepted', route=path)
        assert_no_credential(product_client.post(path, json=payload))
        if failure == 'capacity':
            m.AuditState.update(records=occupancy).execute()
        else:
            assert seen == [1]

    assert digests() == before
    assert product_client.get('/auth/security').json['recovery_remaining'] == remaining
    assert not audit_rows('authentication.recovery.regenerated').exists()

    response = product_client.post(path, json=payload)
    assert response.status_code == 200 and len(set(response.json['recovery_codes'])) == 10
    assert response.headers['Cache-Control'] == 'no-store'
    assert product_client.get('/auth/security').json['recovery_remaining'] == 10
    assert not before.intersection(digests())
    assert product_client.post(path, json=payload).status_code == 400
    assert audit_rows('authentication.recovery.regenerated', 'succeeded').count() == 1


def test_required_enrollment_audit_failure_rolls_back_and_retries(
        app, product, clock, audit_on, monkeypatch):
    m.AuthenticationPolicy.update(mode='all', grace_until=0).execute()
    client = app.test_client()
    started = login(client)
    assert started.status_code == 202 and started.json['status'] == 'enrollment_required'
    data = client.post('/auth/enrollment/start', json={'challenge': started.json['challenge']}).json
    body = {'challenge': data['challenge'], 'otp': pyotp.TOTP(data['secret']).at(clock[0])}
    before = security.user_epoch(product.admin.user_id)
    with monkeypatch.context() as fault:
        seen = fail_audit_insert(fault, 'authentication.verified', 'succeeded')
        assert_no_credential(client.post('/auth/enrollment/confirm', json=body))
    assert seen == [1]
    assert not totp.has_factor(product.admin.user_id)
    assert not digests() and security.user_epoch(product.admin.user_id) == before
    assert client.get_cookie('access_token_cookie') is None
    retried = client.post('/auth/enrollment/confirm', json=body)
    assert retried.status_code == 200
    assert len(retried.json['recovery_codes']) == 10
    assert client.get('/auth/security').status_code == 200


@pytest.mark.parametrize('api', [False, True])
def test_recovery_login_rolls_back_if_final_reserve_slot_is_insufficient(
        app, product_client, product, clock, audit_on, monkeypatch, api):
    secret, codes = setup(product_client, product, clock)
    client = app.test_client()
    challenge = login(client, api=api).json['challenge']
    before = security.user_epoch(product.admin.user_id)
    monkeypatch.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
    m.AuditState.update(records=199).execute()
    assert_no_credential(complete(client, challenge, secret, clock, api=api, recovery=codes[0]))
    assert m.AuditState.get_by_id(1).records == 199
    assert security.user_epoch(product.admin.user_id) == before
    assert m.RecoveryCode.get(m.RecoveryCode.digest == security.digest(codes[0].replace('-', ''))).used_at is None
    assert product_client.get('/auth/security').status_code == 200
    m.AuditState.update(records=100).execute()
    success = complete(client, challenge, secret, clock, api=api, recovery=codes[0])
    assert success.status_code == 200
    assert (bool(success.json.get('access_token')) if api else bool(client.get_cookie('access_token_cookie')))
    assert product_client.get('/auth/security').status_code == 401
    assert audit_rows('authentication.recovery.used').count() == 1


def test_disabled_export_does_not_consume_reserve_on_valid_login(
        app, product_client, product, clock, audit_on, monkeypatch):
    secret, _ = setup(product_client, product, clock)
    m.AuditDestination.update(enabled=False).execute()
    assert not events.enabled()
    monkeypatch.setenv('ROXYWI_AUDIT_MAX_EVENTS', '100')
    m.AuditState.update(records=200).execute()
    client = app.test_client()
    result = complete(client, login(client).json['challenge'], secret, clock)
    assert result.status_code == 200
    assert client.get('/auth/security').status_code == 200
    assert m.AuditState.get_by_id(1).records == 200
    assert not audit_rows('authentication.verified').exists()
    assert m.AuthenticationEvent.select().where(m.AuthenticationEvent.event == 'authentication.verified').count() == 1


@pytest.mark.parametrize('path', ['/auth/reauthenticate', '/auth/totp/setup', '/auth/policy', '/auth/totp'])
def test_reauthentication_password_kdf_does_not_hold_sqlite_write_lock(
        product_client, product, monkeypatch, path):
    original = security.Tools.check_password
    observed = []

    def check(password, hashed):
        with sqlite3.connect(product.db.database, timeout=0) as separate:
            separate.execute('BEGIN IMMEDIATE')
            observed.append(True)
        return original(password, hashed)

    monkeypatch.setattr(security.Tools, 'check_password', staticmethod(check))
    method = 'DELETE' if path == '/auth/totp' else 'POST'
    result = product_client.open(path, method=method, json={'purpose': 'totp.setup', 'password': PASSWORD, 'mode': 'off'})
    assert result.status_code == 200
    if path == '/auth/reauthenticate':
        assert result.json['reauth_token']
    assert observed == [True]


def test_personal_token_with_local_totp_and_external_audit(product_client, product, clock, audit_on):
    from tests.product.test_personal_tokens import URL, api, body
    secret, _ = setup(product_client, product, clock)
    proof = product_client.post('/auth/reauthenticate', json={
        'purpose': 'personal_token.create', 'password': PASSWORD, 'otp': pyotp.TOTP(secret).at(clock[0]),
    })
    assert proof.status_code == 200
    payload = body(reauth_token=proof.json['reauth_token'])
    payload.pop('password')
    issued = product_client.post(URL, json=payload)
    assert issued.status_code == 201
    assert api(product_client.application, issued.json['access_token']).get('/api/servers').status_code == 200
    assert product_client.post(URL, json=payload).status_code == 403
    assert m.PersonalAccessToken.select().count() == 1
    assert audit_rows('auth.personal_token.created', 'succeeded').count() == 1


@pytest.mark.parametrize('path,issued', [
    ('/auth/reauthenticate', 'reauth_token'),
    ('/auth/totp/setup', 'challenge'),
])
def test_last_recovery_code_is_consumed_only_with_a_delivered_challenge(
        product_client, product, clock, audit_on, monkeypatch, path, issued):
    secret, codes = setup(product_client, product, clock)
    user_id = product.admin.user_id
    for code in codes[:-1]:
        assert security.verify_recovery(product.admin, code)
    assert product_client.get('/auth/security').json['recovery_remaining'] == 1
    data = {'purpose': 'totp.setup', 'password': PASSWORD, 'recovery_code': codes[-1]}
    accepted = audit_rows('request.finished', 'accepted').count()
    before = m.AuthenticationChallenge.select().count()
    with monkeypatch.context() as fault:
        seen = fail_audit_insert(fault, 'request.finished', 'accepted')
        response = product_client.post(path, json=data)
    assert product_client.get('/auth/security').json['recovery_remaining'] == 1
    assert_no_credential(response)
    assert seen == [1]
    assert m.AuthenticationChallenge.select().count() == before
    assert audit_rows('request.finished', 'denied').count() == 1
    assert audit_rows('request.finished', 'accepted').count() == accepted

    result = product_client.post(path, json=data)
    assert result.status_code == 200 and result.json[issued]
    assert audit_rows('request.finished', 'accepted').count() == accepted + 1
    assert product_client.get('/auth/security').json['recovery_remaining'] == 0
    assert product_client.post(path, json=data).status_code == 400
    assert security.state(product.admin).failed_attempts == 1
    if issued == 'reauth_token':
        proof = {'reauth_token': result.json[issued]}
        with monkeypatch.context() as fault:
            fail_audit_insert(fault, 'request.finished', 'accepted')
            assert_no_credential(product_client.post('/auth/totp/setup', json=proof))
        result = product_client.post('/auth/totp/setup', json=proof)
        assert result.status_code == 200
        assert product_client.post('/auth/totp/setup', json=proof).status_code == 400

    assert decrypt_password(m.TotpCredential.get_by_id(user_id).secret_encrypted) == secret
    confirmation = {'challenge': result.json['challenge'], 'otp': pyotp.TOTP(result.json['secret']).at(clock[0])}
    assert product_client.post('/auth/totp/confirm', json=confirmation).status_code == 200
    assert decrypt_password(m.TotpCredential.get_by_id(user_id).secret_encrypted) == result.json['secret']


@pytest.mark.parametrize('path,method,event', [
    ('/auth/totp', 'DELETE', 'authentication.totp.removed'),
    ('/auth/policy', 'POST', 'authentication.policy.changed'),
])
def test_factor_and_policy_result_failures_keep_sessions_until_successful_retry(
        app, product_client, product, clock, audit_on, monkeypatch, path, method, event):
    secret, _ = setup(product_client, product, clock)
    other = app.test_client()
    other.environ_base['HTTP_ACCEPT'] = 'application/json'
    challenge = login(other).json['challenge']
    assert complete(other, challenge, secret, clock).status_code == 200
    clock[0] += 30
    user_id = product.admin.user_id
    epoch = security.user_epoch(user_id)
    policy = security.policy()
    previous_codes = digests()
    accepted = audit_rows('request.finished', 'accepted').count()
    local_events = m.AuthenticationEvent.select().where(m.AuthenticationEvent.event == event)
    data = {'password': PASSWORD, 'otp': pyotp.TOTP(secret).at(clock[0])}
    if path == '/auth/policy':
        data.update(mode='all', grace_days=2)
    with monkeypatch.context() as fault:
        seen = fail_audit_insert(fault, 'request.finished', 'accepted')
        response = product_client.open(path, method=method, json=data)
    assert security.user_epoch(user_id) == epoch
    assert_no_credential(response)
    assert seen == [1]
    for client in (product_client, other):
        assert client.get('/auth/security').status_code == 200
    assert totp.has_factor(user_id) and digests() == previous_codes
    assert security.policy().mode == policy.mode == 'off'
    assert security.policy().grace_until == policy.grace_until
    assert not local_events.exists() and not audit_rows(event).exists()
    assert audit_rows('request.finished', 'denied').count() == 1
    assert audit_rows('request.finished', 'accepted').count() == accepted

    result = product_client.open(path, method=method, json=data)
    assert result.status_code == 200 and result.json['status'] == 'done'
    assert security.user_epoch(user_id) == epoch + 1
    for client in (product_client, other):
        assert client.get('/auth/security').status_code == 401
    if path == '/auth/policy':
        assert security.policy().mode == 'all' and totp.has_factor(user_id)
        assert digests() == previous_codes
    else:
        assert security.policy().mode == 'off' and not totp.has_factor(user_id)
        assert not digests()
    assert local_events.count() == audit_rows(event, 'succeeded').count() == 1
    assert audit_rows('request.finished', 'accepted').count() == accepted + 1


def test_commit_failure_after_successful_insert_still_records_denial(
        product_client, product, audit_on, monkeypatch):
    database = type(product.db)
    commit = database.commit

    def reject_success(self):
        if audit_rows('request.finished', 'accepted').exists():
            raise events.AuditStorageUnavailable('Synthetic commit failure')
        return commit(self)

    with monkeypatch.context() as fault:
        fault.setattr(database, 'commit', reject_success)
        response = product_client.post('/auth/totp/setup', json={'password': PASSWORD})
    assert_no_credential(response)
    assert not m.AuthenticationChallenge.select().exists()
    assert not audit_rows('request.finished', 'accepted').exists()
    assert audit_rows('request.finished', 'denied').count() == 1
    assert product_client.post('/auth/totp/setup', json={'password': PASSWORD}).status_code == 200
    assert audit_rows('request.finished', 'accepted').count() == 1
