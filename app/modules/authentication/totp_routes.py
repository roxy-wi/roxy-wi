"""Local TOTP setup and removal; setup secrets never leave this origin."""
import base64
import io
import json
import qrcode
from peewee import DatabaseError
from flask import Blueprint, request, jsonify, g
from flask_jwt_extended import jwt_required, set_access_cookies
from app.modules.authentication import security, totp
from app.modules.authentication.routes import (
    actor, audit_events, audit_http, audit_unavailable, body, finish_login, public_error, sensitive_response,
)
from app.modules.db import local_authentication as auth_db
from app.modules.roxywi import auth
from app.modules.roxywi.exception import RoxywiPublicError

bp = Blueprint('local_totp', __name__)
bp.register_error_handler(RoxywiPublicError, public_error)
bp.register_error_handler(audit_events.AuditStorageUnavailable, audit_unavailable)

def setup_response(user, payload, token):
    stream = io.BytesIO()
    qrcode.make(payload['uri']).save(stream, format='PNG')
    response = jsonify(status='setup', challenge=token, secret=payload['secret'],
                       qr='data:image/png;base64,' + base64.b64encode(stream.getvalue()).decode('ascii'))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.post('/auth/enrollment/start')
def enrollment_start():
    data = body()
    channel = data.get('channel', 'web')
    if channel not in ('web', 'api'):
        raise RoxywiPublicError('Invalid authentication request')
    binding = security.browser_binding() if channel == 'web' else ''
    original = data.get('challenge')
    resume_only = data.get('resume_only', False)
    if not isinstance(resume_only, bool) or (resume_only and channel != 'web'):
        raise RoxywiPublicError('Invalid authentication request')
    continuation = None
    if channel == 'web' and isinstance(original, str) and 1 <= len(original) <= 256:
        # The old login token and browser binding identify exactly one previously
        # authorized TOTP setup, even after the login challenge is consumed.
        continuation = security.operation_token(original, binding, 'totp:enrollment')
    response = None
    had_continuation = None
    try:
        # Select the owner from either side of the atomic transition. Once the
        # parent row is locked, inspect_challenge reads the live continuation.
        candidate = None
        if continuation:
            candidate = (auth_db.challenge(security.digest(original)) or
                         auth_db.challenge(security.digest(continuation)))
        with security.atomic():
            if continuation and candidate:
                owner, _ = security.capture_account(candidate.user_id)
                resumed = security.inspect_challenge(owner, continuation, 'totp:enrollment', binding)
                had_continuation = bool(resumed)
                if resumed and not security.has_factor(owner.user_id):
                    response = setup_response(owner, resumed[0], continuation)
            if response is None and resume_only:
                # A reconciliation check must never create a setup or spend the login challenge.
                if continuation and candidate:
                    pending = security.inspect_challenge(owner, original, 'login:web', binding)
                    if pending and pending[0].get('enrollment') and not security.has_factor(owner.user_id):
                        response = jsonify(status='not_started')
                        response.headers['Cache-Control'] = 'no-store'
            elif response is None:
                result = security.consume_challenge(original, 'login:' + channel, binding=binding,
                    verify=lambda user, payload: payload.get('enrollment') and not security.has_factor(user.user_id))
                if result:
                    user, login_payload = result
                    security.assert_unchanged(user, login_payload['_verified_proof']['auth_epoch'],
                                              login_payload['_verified_proof']['auth_account'])
                    payload = dict(totp.setup_payload(user), next=login_payload.get('next'), channel=channel)
                    token = security.issue_challenge(user, 'totp:enrollment', payload, binding=binding,
                        not_after=login_payload['_expires_at'] if channel == 'web' else None, token=continuation)
                    response = setup_response(user, payload, token)
            if response is not None:
                audit_http.record_result(response.status_code)
    except (DatabaseError, audit_events.AuditStorageUnavailable):
        response = jsonify(error='Enrollment storage is temporarily unavailable; try again',
                           code='enrollment_not_started' if had_continuation is False else 'enrollment_state_unknown')
        response.headers['Cache-Control'] = 'no-store'
        return response, 503
    if response is None:
        raise RoxywiPublicError('Enrollment request expired')
    g.local_credential_audit_committed = True
    return response


@bp.post('/auth/enrollment/confirm')
def enrollment_confirm():
    data = body()
    channel = data.get('channel', 'web')
    with security.atomic():
        result = security.consume_challenge(data.get('challenge'), 'totp:enrollment',
            binding=security.browser_binding() if channel == 'web' else '',
            verify=lambda user, payload: payload.get('channel') == channel and totp.activate(user, payload, data.get('otp')))
        if result:
            user, payload = result
            codes = security.recovery_codes(user)
            security.revoke_sessions(user, 'authentication.totp.enrolled')
            payload['_proof'] = security.login_proof(user, 'totp')
            response = finish_login(user, payload, channel, 'totp')
            response.set_data(json.dumps({**response.get_json(), 'recovery_codes': codes}))
            response.headers['Cache-Control'] = 'no-store'
            return response
    raise RoxywiPublicError('Invalid or expired setup code')


@bp.post('/auth/totp/setup')
@jwt_required(locations=['cookies'])
def totp_setup():
    user, data = actor(), body()
    expected = security.expected_snapshot(user)
    expected_epoch, expected_account = expected['auth_epoch'], expected['auth_account']

    def prepare(verified_user):
        security.assert_unchanged(user, expected_epoch, expected_account)
        payload = totp.setup_payload(verified_user)
        payload['replace'] = totp.has_factor(verified_user.user_id)
        token = security.issue_challenge(verified_user, 'totp:setup', payload, binding=security.session_binding())
        return setup_response(verified_user, payload, token)

    return sensitive_response(user, data, 'totp.setup', prepare)


@bp.post('/auth/totp/confirm')
@jwt_required(locations=['cookies'])
def totp_confirm():
    user, data = actor(), body()
    with security.atomic():
        result = security.consume_challenge(data.get('challenge'), 'totp:setup', binding=security.session_binding(),
            verify=lambda actual, payload: actual.user_id == user.user_id and totp.activate(actual, payload, data.get('otp')))
        if result:
            codes = security.recovery_codes(user)
            security.revoke_sessions(user, 'authentication.totp.enrolled')
            proof = security.login_proof(user, 'totp')
            response = jsonify(status='done', recovery_codes=codes)
            set_access_cookies(response, auth.create_jwt_token(dict(user=user.user_id, group=user.group_id, **proof)))
            response.headers['Cache-Control'] = 'no-store'
            audit_http.record_result(response.status_code)
    if not result:
        raise RoxywiPublicError('Invalid or expired setup code')
    g.local_credential_audit_committed = True
    return response


@bp.delete('/auth/totp')
@jwt_required(locations=['cookies'])
def totp_remove():
    user, data = actor(), body()
    expected = security.expected_snapshot(user)
    expected_epoch, expected_account = expected['auth_epoch'], expected['auth_account']

    def remove(verified_user):
        totp.remove(verified_user, expected_epoch, expected_account)
        return jsonify(status='done')

    return sensitive_response(user, data, 'totp.remove', remove)
