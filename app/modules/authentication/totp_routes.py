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
    try:
        with security.atomic():
            result = security.consume_challenge(data.get('challenge'), 'login:' + channel, binding=binding,
                verify=lambda user, payload: payload.get('enrollment') and not security.has_factor(user.user_id))
            if result:
                user, login_payload = result
                security.assert_unchanged(user, login_payload['_verified_proof']['auth_epoch'],
                                          login_payload['_verified_proof']['auth_account'])
                payload = dict(totp.setup_payload(user), next=login_payload.get('next'), channel=channel)
                token = security.issue_challenge(user, 'totp:enrollment', payload, binding=binding,
                    not_after=login_payload['_expires_at'] if channel == 'web' else None)
                response = setup_response(user, payload, token)
                audit_http.record_result(response.status_code)
    except DatabaseError:
        response = jsonify(error='Enrollment storage is temporarily unavailable; try again')
        response.headers['Cache-Control'] = 'no-store'
        return response, 503
    if not result:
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
