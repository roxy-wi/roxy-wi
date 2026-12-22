import json
import re

from flask import jsonify, request, render_template, session, g
from peewee import DatabaseError
from flask_jwt_extended import jwt_required, get_jwt, set_access_cookies
from app.routes.passkeys import bp
from app.modules.authentication import passkeys, security
from app.modules.authentication.routes import audit_unavailable, passkey_storage_unavailable, sensitive_response
from app.modules.audit import events as audit_events, http as audit_http
from app.modules.db import passkey as db
from app.modules.db import local_authentication as auth_db
from app.modules.roxywi import auth, common
from app.middleware import get_user_params
from app.modules.roxywi.exception import RoxywiPublicError
from app.modules.server.ssh import decrypt_password


@bp.app_context_processor
def passkey_availability():
    return {'passkeys_available': passkeys.enabled(),
            'passkey_sign_in_available': passkeys.current_address_allowed()}


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise passkeys.PasskeyError('A JSON request is required')
    return data


def user():
    if request.headers.get('Authorization'):
        raise passkeys.PasskeyError('Use an interactive browser session')
    return passkeys.local_user(security.session_user(get_jwt()))


def protected_origin():
    passkeys.check_origin()
    # Management must use the interactive cookie identity and its CSRF protection.
    if request.headers.get('Authorization'):
        raise passkeys.PasskeyError('Use an interactive browser session')


@bp.errorhandler(passkeys.PasskeyError)
def safe_error(error):
    return jsonify(error=str(error)), 400


@bp.errorhandler(RoxywiPublicError)
def public_error(error):
    return jsonify(error=error.public_message), 400


bp.register_error_handler(audit_events.AuditStorageUnavailable, audit_unavailable)


bp.register_error_handler(DatabaseError, passkey_storage_unavailable)


@bp.get('')
@jwt_required(locations=['cookies'])
@get_user_params()
def page():
    owner = user()
    security.browser_binding()  # Set before a completion response can be lost.
    credentials = passkeys.list_credentials(owner.user_id)
    return render_template('local_passkeys.html', lang=common.get_user_lang_for_flask(),
        passkeys=credentials, passkeys_configured=passkeys.enabled(),
        passkeys_enabled=passkeys.current_address_allowed(),
        passkeys_at_limit=len(credentials) >= 10,
        passkeys_last_required=len(credentials) == 1 and passkeys.remaining_factor_count(owner, credentials) == 1
                              and security.policy_applies(owner))


def operation_id(data):
    value = data.get('operation_id')
    if value is not None and (not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{32}', value)):
        raise passkeys.PasskeyError('Invalid registration operation')
    return value


def receipt_binding(context):
    return context.get('registration_browser', '') + ':' + context.get('operation_id', '')


@bp.post('/management/check')
@jwt_required(locations=['cookies'])
def management_check():
    protected_origin()
    data = body()
    owner = user()
    with security.atomic():
        owner = security.bind_snapshot(owner.user_id, security.expected_snapshot(owner))
        passkeys.check_action(owner, data.get('purpose'), data.get('credential_hash'))
    return jsonify(allowed=True)


@bp.post('/register/options')
@jwt_required(locations=['cookies'])
def register_options():
    protected_origin()
    owner = user()
    data = body()
    operation = operation_id(data)
    proof = data.get('reauth_token')
    binding = security.session_binding()

    def validate(verified_user):
        passkeys.check_action(verified_user, 'passkeys.register')

    if operation is None:
        def validate_legacy(verified_user):
            validate(verified_user)
            authority = security.inspect_challenge(verified_user, proof, 'reauth:passkeys.register', binding)
            if authority and authority[0].get('operation_id') is not None:
                raise passkeys.PasskeyError('Registration operation is required')
        return sensitive_response(owner, data, 'passkeys.register',
            lambda verified: jsonify(passkeys.begin_registration(verified, binding)), before_verify=validate_legacy)
    if not isinstance(proof, str) or not 1 <= len(proof) <= 256:
        raise passkeys.PasskeyError('Authentication proof is required')
    registration = security.digest('passkeys.register:' + proof + ':' + operation)
    context = {'operation_id': operation, 'registration_browser': security.browser_binding()}
    with security.atomic():
        validate(security.bind_snapshot(owner.user_id, security.expected_snapshot(owner)))
        existing = security.inspect_challenge(owner, registration, 'passkeys.register', binding)
        if existing:
            payload, expires_at = existing
            if payload['context'] != context:
                raise passkeys.PasskeyError('Registration browser changed')
            return jsonify(passkeys.registration_options(owner, payload, registration, expires_at))
        authority = security.inspect_challenge(owner, proof, 'reauth:passkeys.register', binding)
        if not authority:
            raise passkeys.PasskeyError('Authentication proof expired or was already used')
        if authority[0].get('operation_id') not in (None, operation):
            raise passkeys.PasskeyError('Authentication proof is for a different operation')
        return sensitive_response(owner, data, 'passkeys.register',
            lambda verified: jsonify(passkeys.begin_registration(verified, binding, context=context,
                                  not_after=authority[1], token=registration)), before_verify=validate)


def remember_registration(user, payload, data, *, issued_recovery_codes):
    context = payload.get('context', {})
    if context.get('operation_id'):
        security.issue_challenge(user, 'passkeys.register.completed',
            {'recovery_codes_issued': issued_recovery_codes}, binding=receipt_binding(context),
            not_after=payload['_expires_at'], token=data['challenge_token'])


@bp.post('/register/status')
def register_status():
    # A successful registration invalidates the old JWT. Only report completion
    # to the same browser with both transient operation secrets, never log it in.
    protected_origin()
    data = body()
    operation = operation_id(data)
    token = data.get('challenge_token')
    outcome = {'completed': False}
    browser = session.get('local_auth_binding')
    if browser and operation and isinstance(token, str) and 1 <= len(token) <= 256:
        with auth_db.transaction(write=False):
            receipt = auth_db.challenge(security.digest(token))
            if (receipt and receipt.purpose == 'passkeys.register.completed' and receipt.expires_at >= security.now()
                    and receipt.binding == security.digest(receipt_binding({
                        'registration_browser': browser, 'operation_id': operation}))):
                owner = auth_db.user_by_id(receipt.user_id)
                state = auth_db.state(receipt.user_id)
                if (owner and owner.enabled and security.local_user(owner) and state
                        and receipt.epoch == state.epoch and receipt.password_version == security.password_version(owner)):
                    outcome['completed'] = True
                    if json.loads(decrypt_password(receipt.payload)).get('recovery_codes_issued'):
                        outcome['recovery_codes_issued'] = True
    return jsonify(outcome)


@bp.post('/register/finish')
@jwt_required(locations=['cookies'])
def register_finish():
    protected_origin()
    owner = user()
    data = body()
    failed = None
    with security.atomic():
        try:
            owner, payload = passkeys.complete_registration(owner, data, security.session_binding())
        except passkeys.PasskeyError as error:
            failed = error
        if failed is None:
            codes = security.recovery_codes(owner) if not auth_db.has_recovery(owner.user_id) else []
            security.revoke_sessions(owner, event='authentication.passkey.enrolled')
            proof = security.login_proof(owner, 'passkey')
            remember_registration(owner, payload, data, issued_recovery_codes=bool(codes))
            response = jsonify(status='done', recovery_codes=codes)
            claims = {'user': owner.user_id, 'group': str(owner.group_id), **proof}
            set_access_cookies(response, auth.create_jwt_token(claims))
            audit_http.record_result(response.status_code)
    if failed:
        raise failed
    g.local_credential_audit_committed = True
    return response


@bp.post('/<credential_hash>/remove')
@jwt_required(locations=['cookies'])
def remove(credential_hash):
    protected_origin()
    owner = user()

    def remove_verified(verified_user):
        passkeys.remove_credential(verified_user, credential_hash)
        return jsonify(status='done', sign_in_required=True)

    return sensitive_response(owner, body(), 'passkeys.remove', remove_verified,
        before_verify=lambda verified: passkeys.check_action(verified, 'passkeys.remove', credential_hash),
        proof_action=credential_hash)

@bp.post('/login/options')
def login_options():
    passkeys.check_origin()
    data = body()
    login = data.get('login', '')
    if not isinstance(login, str) or len(login) > 128:
        raise passkeys.PasskeyError('Passkey authentication is unavailable')
    owner = db.user_by_login(login)
    if not owner:
        raise passkeys.PasskeyError('Passkey authentication is unavailable')
    try:
        owner, _expected = security.capture_account(owner.user_id)
        if owner.username != login:
            raise passkeys.PasskeyError('Passkey authentication is unavailable')
        return jsonify(passkeys.begin_authentication(owner, passkeys.browser_binding()))
    except passkeys.PasskeyError:
        raise passkeys.PasskeyError('Passkey authentication is unavailable') from None


@bp.post('/login/finish')
def login_finish():
    passkeys.check_origin()
    data = body()
    failed = None
    with security.atomic():
        try:
            owner, payload = passkeys.complete_authentication(data, passkeys.browser_binding())
        except passkeys.PasskeyError as error:
            failed = error
        if failed is None:
            security.record(owner.user_id, 'authentication.passkey.login')
            params = {'user': owner.user_id, 'group': str(owner.group_id),
                      **security.proof_from_challenge(payload, 'passkey')}
            response = auth.do_login(params, data.get('next', ''))
            audit_http.record_result(response.status_code)
    if failed:
        raise failed
    g.local_credential_audit_committed = True
    return response


@bp.post('/factor/options')
def factor_options():
    passkeys.check_origin()
    data = body()
    purpose = data.get('purpose', 'login:web')
    if purpose not in ('login:web', 'login:api'):
        raise passkeys.PasskeyError('Invalid authentication purpose')

    def options(owner, replacement):
        result = passkeys.begin_authentication(owner, passkeys.browser_binding(), purpose='passkeys.factor')
        result['login_challenge'] = replacement
        response = jsonify(result)
        audit_http.record_result(response.status_code)
        return response

    response = security.rotate_login_challenge(data.get('login_challenge', ''), purpose,
        security.browser_binding() if purpose == 'login:web' else '', options)
    if response is None:
        raise passkeys.PasskeyError('Password authentication challenge expired')
    g.local_credential_audit_committed = True
    return response

@bp.post('/reauth/options')
@jwt_required(locations=['cookies'])
def reauth_options():
    protected_origin()
    data = body()
    purpose = data.get('purpose', '')
    if not isinstance(purpose, str) or len(purpose) > 60 or not purpose:
        raise passkeys.PasskeyError('A sensitive action purpose is required')
    owner = user()
    context = {}
    if purpose in ('passkeys.register', 'passkeys.remove') and 'operation_id' in data:
        context = {'operation_id': operation_id(data),
                   'action': data.get('credential_hash') if purpose == 'passkeys.remove' else None}
    with security.atomic():
        owner = security.bind_snapshot(owner.user_id, security.expected_snapshot(owner))
        if context:
            passkeys.check_action(owner, purpose, context['action'])
        return jsonify(passkeys.begin_authentication(owner, security.session_binding(),
                       purpose='passkeys.reauth:' + purpose, context=context))


@bp.post('/reauth/finish')
@jwt_required(locations=['cookies'])
def reauth_finish():
    protected_origin()
    data = body()
    purpose = data.get('purpose', '')
    if not isinstance(purpose, str) or len(purpose) > 60 or not purpose:
        raise passkeys.PasskeyError('A sensitive action purpose is required')
    failed = None
    with security.atomic():
        try:
            owner, payload = passkeys.complete_authentication(data, security.session_binding(),
                purpose='passkeys.reauth:' + purpose, expected_user=user())
        except passkeys.PasskeyError as error:
            failed = error
        if failed is None:
            context = payload.get('context', {})
            if context:
                passkeys.check_action(owner, purpose, context['action'])
            token = security.issue_challenge(owner, 'reauth:' + purpose, context,
                        binding=security.session_binding(), ttl=120)
            response = jsonify(reauth_token=token)
            audit_http.record_result(response.status_code)
    if failed:
        raise failed
    g.local_credential_audit_committed = True
    return response

@bp.post('/enrollment/options')
def enrollment_options():
    passkeys.check_origin()
    data = body()
    operation = operation_id(data)
    binding = security.browser_binding()
    if 'name' in data:
        passkeys.validate_name(data['name'])

    def options(owner, replacement, payload, expires_at):
        context = {'enrollment': True, 'next': payload.get('next', ''), 'login_challenge': replacement}
        token = None
        if operation:
            context.update(operation_id=operation, registration_browser=binding)
            token = security.operation_token(operation, binding, 'passkeys.enrollment:' + replacement)
            existing = security.inspect_challenge(owner, token, 'passkeys.enrollment', binding)
            if existing:
                result = passkeys.registration_options(owner, existing[0], token, existing[1])
                response = jsonify({**result, 'login_challenge': replacement})
                audit_http.record_result(response.status_code)
                return response
        result = passkeys.begin_registration(owner, binding, purpose='passkeys.enrollment',
            context=context, not_after=expires_at, token=token)
        result['login_challenge'] = replacement
        response = jsonify(result)
        audit_http.record_result(response.status_code)
        return response

    response = security.rotate_login_challenge(data.get('challenge', ''), 'login:web', binding, options,
                                               enrollment=True, retain=bool(operation))
    if response is None:
        raise passkeys.PasskeyError('Enrollment request expired')
    g.local_credential_audit_committed = True
    return response


@bp.post('/enrollment/finish')
def enrollment_finish():
    passkeys.check_origin()
    data = body()
    failed = None
    with security.atomic():
        try:
            owner, payload = passkeys.complete_registration(None, data, security.browser_binding(),
                                                            purpose='passkeys.enrollment')
        except passkeys.PasskeyError as error:
            failed = error
        if failed is None:
            codes = security.recovery_codes(owner)
            security.revoke_sessions(owner, event='authentication.passkey.enrolled')
            proof = security.login_proof(owner, 'passkey')
            remember_registration(owner, payload, data, issued_recovery_codes=bool(codes))
            security.record(owner.user_id, 'authentication.verified')
            response = auth.do_login({'user': owner.user_id, 'group': str(owner.group_id),
                                     **proof}, payload.get('context', {}).get('next', ''))
            response.set_data(json.dumps({**response.get_json(), 'recovery_codes': codes}))
            audit_http.record_result(response.status_code)
    if failed:
        raise failed
    g.local_credential_audit_committed = True
    return response


@bp.after_request
def no_cache(response):
    response.headers['Cache-Control'] = 'no-store'
    return response
