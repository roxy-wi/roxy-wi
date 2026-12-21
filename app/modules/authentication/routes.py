"""Local factor routes: cookie management requires Flask-JWT CSRF validation."""
import re
from flask import Blueprint, request, jsonify, render_template, g
from flask_jwt_extended import jwt_required, get_jwt
from peewee import DatabaseError

from app.modules.authentication import security
from app.modules.audit import events as audit_events, http as audit_http
from app.modules.db import local_authentication as db
from app.modules.roxywi import auth, logger
from app.modules.roxywi.exception import RoxywiPublicError

bp = Blueprint('local_auth', __name__)


@bp.app_context_processor
def local_provider_availability():
    import importlib.util
    return {name + '_installed': importlib.util.find_spec('app.modules.authentication.' + provider) is not None
            for name, provider in (('local_totp', 'totp'), ('local_passkeys', 'passkeys'))}


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise RoxywiPublicError('A JSON object is required')
    return data


def actor():
    if 'Authorization' in request.headers:
        raise RoxywiPublicError('Use the browser session without an Authorization header')
    claims = get_jwt()
    if claims.get('credential_type') == 'pat':
        raise RoxywiPublicError('Interactive authentication is required')
    return security.session_user(claims)


@bp.errorhandler(RoxywiPublicError)
def public_error(error):
    return jsonify(status='failed', error=error.public_message), 400



def audit_unavailable(_error):
    response = jsonify(status='failed', error='Audit storage unavailable; please try again')
    response.status_code = 503
    response.headers['Cache-Control'] = 'no-store'
    return response


bp.register_error_handler(audit_events.AuditStorageUnavailable, audit_unavailable)


def passkey_storage_unavailable(_error):
    # Do not log credential material, query parameters, or database diagnostics.
    logger.error('Passkey storage unavailable', route=request.endpoint)
    response = jsonify(error='Passkey storage unavailable; try again', code='passkey_storage')
    response.headers['Cache-Control'] = 'no-store'
    return response, 503


def finish_login(user, payload, channel, method):
    params = dict(user=user.user_id, group=str(user.group_id), name=user.username,
                  **(payload['_proof'] if '_proof' in payload else security.proof_from_challenge(payload, method)))
    security.record(user.user_id, 'authentication.verified')
    if channel == 'api':
        return jsonify(access_token=auth.create_jwt_token(params))
    return auth.do_login(params, payload.get('next'))


@bp.post('/auth/login/complete')
def login_complete():
    data = body()
    try:
        return _complete_login(data)
    except DatabaseError as error:
        if 'passkey_challenge' not in data:
            raise
        return passkey_storage_unavailable(error)


def _complete_login(data):
    channel = data.get('channel', 'web')
    if channel not in ('web', 'api'):
        raise RoxywiPublicError('Invalid authentication request')
    raw_token = data.get('challenge')
    challenge_before = db.challenge(security.digest(raw_token)) if isinstance(raw_token, str) and len(raw_token) <= 256 else None
    attempts_before = challenge_before.attempts if challenge_before else -1
    verified_method = []
    def verify(user, payload):
        if payload.get('enrollment'):
            return False
        method = security.verify_factor_kind(user, data)
        if method:
            verified_method.append(method)
        return bool(method)
    with security.atomic():
        result = security.consume_challenge(data.get('challenge'), 'login:' + channel,
            binding=security.browser_binding() if channel == 'web' else '', verify=verify)
        if result:
            user, payload = result
            if verified_method[0] == 'recovery':
                security.revoke_sessions(user, 'authentication.recovery.used')
            payload['_proof'] = security.login_proof(user, verified_method[0])
            return finish_login(user, payload, channel, verified_method[0])
    if not result:
        token = data.get('challenge')
        challenge = db.challenge(security.digest(token)) if isinstance(token, str) and len(token) <= 256 else None
        if challenge and challenge.attempts > attempts_before and not challenge.used:
            security.record(challenge.user_id, 'authentication.factor', 'denied',
                            reason_code='invalid_factor', actor_verified=False)
        return jsonify(status='failed', error='Invalid, expired or already used authentication code'), 401


@bp.get('/security')
@jwt_required(locations=['cookies'])
def security_page():
    from app.modules.roxywi.common import get_users_params, get_user_lang_for_flask

    user = actor()
    g.user_params = get_users_params()
    return render_template(
        'security.html', lang=get_user_lang_for_flask(), local_account=security.local_user(user),
        login_method=get_jwt().get('auth_method'),
    ), {'Cache-Control': 'no-store'}


@bp.get('/auth/security')
@jwt_required(locations=['cookies'])
def security_status():
    user = actor()
    rule = security.policy()
    factors = [p.__name__.split('.')[-1] for p in security.providers() if p.has_factor(user.user_id)]
    return jsonify(
        totp='totp' in factors, factors=factors, policy=rule.mode, grace_until=rule.grace_until,
        admin=security.can_manage_policy(user), local_account=security.local_user(user),
        mfa_required=security.policy_applies(user, rule),
        enrollment_required=security.enrollment_required(user),
        recovery_remaining=db.count_recovery(user.user_id),
    ), {'Cache-Control': 'no-store'}


@bp.post('/auth/recovery-codes')
@jwt_required(locations=['cookies'])
def recovery_regenerate():
    user, data = actor(), body()

    def regenerate(verified_user):
        if not security.has_factor(verified_user.user_id):
            raise RoxywiPublicError('Configure an authentication factor first')
        codes = security.recovery_codes(verified_user)
        security.record(verified_user.user_id, 'authentication.recovery.regenerated')
        return jsonify(recovery_codes=codes)

    return sensitive_response(user, data, 'recovery.regenerate', regenerate)


def sensitive_response(user, data, purpose, operation, *, before_verify=None, proof_action=None):
    """Commit the one-use proof, operation and HTTP audit result together."""
    response = None

    def complete(verified_user):
        nonlocal response
        response = operation(verified_user)
        response.headers['Cache-Control'] = 'no-store'
        audit_http.record_result(response.status_code)

    # The password check runs before taking the write lock. Only a verified
    # challenge runs complete(), so rejected attempts still commit their counters.
    security.require_sensitive_action(user, data, purpose, on_verified=complete,
                                      before_verify=before_verify, proof_action=proof_action)
    g.local_credential_audit_committed = True
    return response


@bp.post('/auth/reauthenticate')
@jwt_required(locations=['cookies'])
def reauthenticate():
    user, data = actor(), body()
    purpose = data.get('purpose')
    if purpose not in ('personal_token.create', 'totp.setup', 'totp.remove', 'recovery.regenerate',
                       'policy.update', 'passkeys.register', 'passkeys.remove'):
        raise RoxywiPublicError('Unknown authentication purpose')

    before_verify = action = operation = replay_token = None
    binding = security.session_binding()

    class AlreadyAuthorized(Exception):
        pass

    if purpose in ('passkeys.register', 'passkeys.remove'):
        import importlib.util
        if importlib.util.find_spec('app.modules.authentication.passkeys') is None:
            raise RoxywiPublicError('Passkeys are unavailable')
        from app.modules.authentication import passkeys
        from app.modules.authentication.passkeys import PasskeyError
        action = data.get('credential_hash') if purpose == 'passkeys.remove' else None
        operation = data.get('operation_id')
        if operation is not None:
            if not isinstance(operation, str) or not re.fullmatch(r'[0-9a-f]{32}', operation):
                raise RoxywiPublicError('Invalid verification operation')
            replay_token = security.operation_token(operation, binding, 'reauth:' + purpose)

        def before_verify(verified_user):
            try:
                passkeys.check_action(verified_user, purpose, action)
            except PasskeyError as error:
                raise RoxywiPublicError(str(error)) from None
            if replay_token:
                previous = security.inspect_challenge(verified_user, replay_token, 'reauth:' + purpose, binding)
                if previous:
                    if previous[0].get('action') != action:
                        raise RoxywiPublicError('Verification is for a different action')
                    raise AlreadyAuthorized(previous[1] - security.now())

    def issue_proof(verified_user):
        token = security.issue_challenge(verified_user, 'reauth:' + purpose,
            {'action': action, 'operation_id': operation}, binding=binding, ttl=120, token=replay_token)
        return jsonify(reauth_token=token, expires_in=120)

    try:
        if data.get('resume') and replay_token:
            with security.atomic():
                before_verify(security.bind_snapshot(user.user_id, security.expected_snapshot(user)))
            raise RoxywiPublicError('Verification was not completed')
        return sensitive_response(user, data, 'reauthenticate:' + purpose, issue_proof, before_verify=before_verify)
    except AlreadyAuthorized as prior:
        response = jsonify(reauth_token=replay_token, expires_in=max(0, prior.args[0]))
        response.headers['Cache-Control'] = 'no-store'
        return response


@bp.post('/auth/policy')
@jwt_required(locations=['cookies'])
def policy_update():
    user, data = actor(), body()
    if not security.can_manage_policy(user):
        return jsonify(error='Forbidden'), 403
    expected = security.expected_snapshot(user)
    expected_epoch, expected_account = expected['auth_epoch'], expected['auth_account']

    def apply_policy(verified_user):
        mode = data.get('mode')
        if mode not in ('off', 'admin', 'all'):
            raise RoxywiPublicError('Invalid policy')
        if mode != 'off' and not security.has_factor(verified_user.user_id):
            raise RoxywiPublicError('Configure your own authentication factor before requiring MFA')
        try:
            days = int(data.get('grace_days', 7))
        except (TypeError, ValueError):
            raise RoxywiPublicError('Enrollment grace must be 1 to 30 days') from None
        if not 1 <= days <= 30:
            raise RoxywiPublicError('Enrollment grace must be 1 to 30 days')
        security.update_policy(verified_user, expected_epoch, expected_account, mode, days)
        return jsonify(status='done', reauthentication_required=True)

    return sensitive_response(user, data, 'policy.update', apply_policy)
