"""Persistent, purpose-bound local authentication. Providers are optional modules."""
import hashlib
import importlib
import importlib.util
import json
import re
import secrets
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.hmac import HMAC

from flask import current_app, has_request_context, session, request, g
from flask_jwt_extended import get_jwt
from app.modules.db import local_authentication as db
from app.modules.roxy_wi_tools import Tools
from app.modules.roxywi.exception import RoxywiPublicError, RoxywiPermissionError
from app.modules.server.ssh import crypt_password, decrypt_password

PROOF_FIELDS = ('auth_epoch', 'auth_account', 'auth_method', 'auth_time', 'credential_version')
COMPLETE_METHODS = ('totp', 'recovery', 'passkey')
MAX_LOCAL_EVENTS = 10000


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def operation_token(operation, binding, purpose):
    """Stable replay key for one browser operation, scoped to a credential session."""
    key = current_app.config['SECRET_KEY']
    key = key.encode('utf-8') if isinstance(key, str) else bytes(key)
    material = json.dumps(['roxywi.local-auth.operation.v1', purpose, binding, operation]).encode()
    mac = HMAC(key, hashes.SHA256())
    mac.update(material)
    return mac.finalize().hex()


def password_version(user):
    # Public JWT claims must not expose a fast verifier for legacy passwords.
    # Flask's stable application key is independent of encrypted-secret rotation.
    from app import app
    key = app.config['SECRET_KEY']
    key = key.encode('utf-8') if isinstance(key, str) else bytes(key)
    material = b'roxywi.local-auth.password-version.v1\x00' + (user.password or '').encode('utf-8')
    # Secret-keyed change marker over a stored hash, never a password verifier.
    mac = HMAC(key, hashes.SHA256())
    mac.update(material)
    return mac.finalize().hex()


def atomic():
    return db.transaction(write=True)


def current_user(user_id):
    return db.current_user(user_id)


def _state_locked(user):
    return db.state(user.user_id, password_version(user), lock=True)


def _snapshot(user, row):
    return dict(_user_id=user.user_id, auth_epoch=row.epoch, auth_account=row.account_id,
                credential_version=password_version(user))


def _locked_account(user_id, allow_disabled=False):
    user = current_user(user_id)
    if user is None or not allow_disabled and not user.enabled:
        raise RoxywiPublicError('Account is unavailable; authenticate again')
    row = _state_locked(user)
    return user, row


def capture_account(user_id, allow_disabled=False):
    """Capture an account before verifying a password, factor or provider binding."""
    with atomic():
        user, row = _locked_account(user_id, allow_disabled)
        snapshot = _snapshot(user, row)
        user._authentication_snapshot = snapshot
        return user, dict(snapshot)


def state(user):
    # Storage lookup never binds a late snapshot to the caller's possibly stale object.
    with atomic():
        _current, row = _locked_account(user.user_id, allow_disabled=True)
        return row


def user_epoch(user_id):
    # Optional PAT verification may run while its caller streams another SELECT.
    # One joined read is coherent and never upgrades that snapshot or mints state.
    row = db.epoch_row(user_id)
    if row is None:
        raise RoxywiPermissionError('Credentials changed during authentication; authenticate again')
    return row.epoch


def user_account_id(user_id):
    return capture_account(user_id, allow_disabled=True)[1]['auth_account']


def expected_snapshot(user):
    expected = getattr(user, '_authentication_snapshot', None)
    if expected is None and has_request_context():
        principal = getattr(g, 'local_auth_principal', None)
        try:
            claims = get_jwt()
        except RuntimeError:
            claims = {}
        if principal and principal.get('jti') == claims.get('jti') and str(principal['snapshot']['_user_id']) == str(user.user_id):
            expected = principal['snapshot']
    if not isinstance(expected, dict):
        raise RoxywiPublicError('Authentication snapshot is required; authenticate again')
    return dict(expected)


def _assert_snapshot(user, row, expected):
    current = _snapshot(user, row)
    if not isinstance(expected, dict) or any(current[key] != expected.get(key) for key in current):
        raise RoxywiPublicError('Account security changed; authenticate again')
    return current


def bind_snapshot(user_id, expected):
    with atomic():
        user, row = _locked_account(user_id)
        user._authentication_snapshot = _assert_snapshot(user, row, expected)
        return user


def session_user(claims):
    principal = getattr(g, 'local_auth_principal', None)
    if not principal or principal.get('jti') != claims.get('jti') or str(principal['snapshot']['_user_id']) != str(claims.get('user_id')):
        raise RoxywiPublicError('Interactive authentication is required')
    return bind_snapshot(claims['user_id'], principal['snapshot'])


def initialize_baseline():
    # The singleton survives user deletion. Reruns never whitelist a new account
    # that reused an older account's numeric ID.
    with atomic():
        rule = lock_policy()
        if rule.baseline_initialized:
            return
        for user in db.all_users():
            db.initialize_legacy_account(user.user_id, password_version(user))
        db.update_policy(rule.id, baseline_initialized=True)


def providers():
    result = []
    for name in ('totp', 'passkeys'):
        module = 'app.modules.authentication.' + name
        if importlib.util.find_spec(module) is not None:
            result.append(importlib.import_module(module))
    return result


def has_factor(user_id, *, locking=True):
    return any(provider.has_factor(user_id) if locking else provider.has_factor(user_id, locking=False)
               for provider in providers())


def local_user(user):
    return not user.ldap_user and bool(user.password)


def policy():
    return db.policy(create=True)


def lock_policy():
    return db.policy(create=True, locking=True)


def policy_applies(user, rule=None, *, locking=True):
    rule = policy() if rule is None else rule
    return local_user(user) and (rule.mode == 'all' or
        (rule.mode == 'admin' and (int(user.role_id) <= 2 or
                                  db.has_admin_membership(user.user_id, locking=locking))))


def can_manage_policy(user):
    return db.manages_group(user.user_id, int(user.group_id))


def enrollment_required(user):
    return policy_applies(user) and not has_factor(user.user_id) and now() >= policy().grace_until


def login_proof(user, method, expected=None):
    expected = expected_snapshot(user) if expected is None else dict(expected)
    with atomic():
        current, row = _locked_account(user.user_id)
        snapshot = _assert_snapshot(current, row, expected)
        return dict(auth_epoch=snapshot['auth_epoch'], auth_account=snapshot['auth_account'],
                    credential_version=snapshot['credential_version'], auth_method=method, auth_time=now())


def proof_from_challenge(payload, method):
    proof = payload['_verified_proof']
    return {**{key: proof[key] for key in PROOF_FIELDS if key in proof}, 'auth_method': method}


def validate_session(claims):
    if claims.get('credential_type') == 'pat':
        module = 'app.modules.api_tokens'
        if importlib.util.find_spec(module) is None:
            return False
        return importlib.import_module(module + '.service').verify(claims)
    try:
        # Validation is a coherent read snapshot, including when called while a
        # handler is streaming another SELECT. SQLite must never upgrade that
        # cursor's WAL snapshot with BEGIN IMMEDIATE (SQLITE_BUSY_SNAPSHOT).
        # Issuance and mutations still bind the captured principal under the
        # current parent-account lock; this read path never initializes state.
        with db.transaction(write=False):
            user = db.user_by_id(claims.get('user_id'))
            if user is None or not user.enabled:
                return False
            row = db.state(user.user_id)
            rule = db.policy()
            if row is None or rule is None:
                return False
            snapshot = _snapshot(user, row)
            if 'auth_epoch' in claims:
                expected = dict(_user_id=user.user_id, **{key: claims.get(key) for key in ('auth_epoch', 'auth_account', 'credential_version')})
                _assert_snapshot(user, row, expected)
            elif not row.legacy_allowed or row.epoch or row.password_version != snapshot['credential_version']:
                return False
            if claims.get('auth_method') != 'oidc' and local_user(user):
                configured = has_factor(user.user_id, locking=False)
                if configured and claims.get('auth_method') not in COMPLETE_METHODS:
                    return False
                if (policy_applies(user, rule, locking=False) and not configured and now() >= rule.grace_until and
                        (not has_request_context() or request.endpoint not in {
                            'local_auth.security_page', 'local_auth.security_status', 'local_auth.reauthenticate',
                            'local_totp.totp_setup', 'local_totp.totp_confirm', 'logout',
                            'passkeys.page', 'passkeys.management_check', 'passkeys.register_options', 'passkeys.register_finish'})):
                    return False
            if has_request_context():
                g.local_auth_principal = dict(jti=claims.get('jti'), snapshot=snapshot)
            return True
    except RoxywiPublicError:
        return False


def record(user_id, event, outcome='success', external=True, reason_code=None, actor_verified=True):
    # Denial accounting survives known export outages; successful changes fail closed.
    db.append_event(user_id, event, outcome, now(), MAX_LOCAL_EVENTS)
    module = 'app.modules.audit.events'
    if external and importlib.util.find_spec('app.modules.audit') is not None:
        adapter = importlib.import_module(module)
        user = db.user_by_id(user_id)
        exported = 'succeeded' if outcome == 'success' else outcome
        details = {'subject_id': str(user_id)}
        if reason_code in ('invalid_assertion', 'invalid_registration', 'invalid_factor',
                           'expired_challenge', 'verification_failed'):
            details['reason_code'] = reason_code
        try:
            # Only a completed login proof can use audit's bounded repair reserve.
            # Configuration changes and denied/unverified attempts remain ordinary writes.
            login_result = (outcome == 'success' and actor_verified and event in {
                'authentication.verified', 'authentication.passkey.login', 'authentication.recovery.used'})
            adapter.record(event, exported, user_id=user_id if actor_verified else None,
                           group_id=int(user.group_id) if user else None, details=details,
                           **({'use_recovery_reserve': True} if login_result else {}))
        except adapter.AuditStorageUnavailable:
            if outcome not in ('denied', 'failed'):
                raise
            # A full external queue must not undo a charged local denial.
            from app.modules.roxywi import logger
            logger.warning('External authentication audit export unavailable',
                           user_id=user_id, event=event)


def issue_challenge(user, purpose, payload=None, binding='', ttl=300, *, not_after=None, token=None):
    expected = getattr(user, '_authentication_snapshot', None)
    with atomic():
        current, row = _locked_account(user.user_id)
        if expected is not None:
            _assert_snapshot(current, row, expected)
        if current.username != user.username or password_version(current) != password_version(user):
            raise RoxywiPublicError('Account credentials changed; authenticate again')
        user = current
        token = token or secrets.token_urlsafe(32)
        timestamp = now()
        expires_at = timestamp + min(ttl, 600)
        if not_after is not None:
            expires_at = min(expires_at, not_after)
        db.prune_challenges(user.user_id, timestamp)
        if db.live_challenges(user.user_id, timestamp) >= 20:
            raise RoxywiPublicError('Too many pending authentication requests; try again later')
        db.create_challenge(token_hash=digest(token), user_id=user.user_id, purpose=purpose,
            epoch=row.epoch, password_version=password_version(user),
            binding=digest(binding) if binding else '',
            payload=crypt_password(json.dumps(payload or {})).decode('ascii'), expires_at=expires_at)
        return token


def inspect_challenge(user, token, purpose, binding):
    """Read an unexpired, unspent continuation for this locked account and binding."""
    if not isinstance(token, str) or not token or len(token) > 256:
        return None
    with atomic():
        current = bind_snapshot(user.user_id, expected_snapshot(user))
        row = _state_locked(current)
        if not local_user(current) or row.blocked_until > now():
            return None
        challenge = db.lock_live_challenge(digest(token), purpose, digest(binding) if binding else '', now())
        if (challenge is None or challenge.user_id != current.user_id or challenge.epoch != row.epoch or
                challenge.password_version != password_version(current)):
            return None
        return json.loads(decrypt_password(challenge.payload)), challenge.expires_at


def consume_challenge(token, purpose, verify=None, binding='', *, on_verified=None):
    """The conditional write locks the challenge before checking/consuming a factor.

    Failed attempts commit; factor counter/recovery-code consumption and successful
    challenge consumption share the transaction. Works across workers on SQLite/MySQL.
    """
    if not isinstance(token, str) or len(token) > 256:
        return None
    token_hash = digest(token)
    candidate = db.challenge(token_hash)
    if candidate is None:
        return None
    user = db.user_by_id(candidate.user_id)
    if user is None:
        return None
    result = None
    with atomic():
        # Parent account, security state, then challenge: compatible with FK deletion.
        user = current_user(user.user_id)
        if user is None:
            return None
        row = _state_locked(user)
        user._authentication_snapshot = _snapshot(user, row)
        db.lock_state_row(user.user_id)
        if not user.enabled or not local_user(user) or row.blocked_until > now():
            return None
        challenge = db.charge_challenge(token_hash, purpose, digest(binding) if binding else '', now())
        if challenge is None:
            return None
        if challenge.epoch != row.epoch or challenge.password_version != password_version(user):
            return None
        payload = json.loads(decrypt_password(challenge.payload))
        try:
            verified = verify is None or verify(user, payload)
        except (ValueError, RoxywiPublicError):
            verified = False
        if verified:
            db.consume_challenge(token_hash)
            db.set_failures(user.user_id, 0, 0)
            payload['_expires_at'] = challenge.expires_at
            payload['_verified_proof'] = dict(_snapshot(user, _state_locked(user)), auth_time=now())
            result = (user, payload)
            if on_verified is not None:
                on_verified(user)
        else:
            failures = row.failed_attempts + 1
            db.set_failures(user.user_id, failures if failures < 5 else 0, now() + 300 if failures >= 5 else 0)
    return result


def rotate_login_challenge(token, purpose, binding, operation, *, enrollment=False, retain=False):
    """Offer a factor without renewing or charging the password challenge."""
    if purpose not in ('login:web', 'login:api') or not isinstance(token, str) or len(token) > 256:
        return None
    token_hash = digest(token)
    candidate = db.challenge(token_hash)
    if candidate is None:
        return None
    with atomic():
        user = current_user(candidate.user_id)
        if user is None:
            return None
        row = _state_locked(user)
        user._authentication_snapshot = _snapshot(user, row)
        db.lock_state_row(user.user_id)
        if not user.enabled or not local_user(user) or row.blocked_until > now():
            return None
        challenge = db.lock_live_challenge(token_hash, purpose, digest(binding) if binding else '', now())
        if challenge is None or challenge.epoch != row.epoch or challenge.password_version != password_version(user):
            return None
        payload = json.loads(decrypt_password(challenge.payload))
        if bool(payload.get('enrollment')) != enrollment or (enrollment and has_factor(user.user_id)):
            return None
        replacement = token if retain else secrets.token_urlsafe(32)
        if not retain and db.rotate_challenge(token_hash, digest(replacement)) != 1:
            return None
        if enrollment:
            return operation(user, replacement, payload, challenge.expires_at)
        return operation(user, replacement)


def verify_recovery(user, value):
    if not isinstance(value, str) or len(value) > 64:
        return False
    normalized = value.replace('-', '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{32}', normalized):
        return False
    return db.consume_recovery(user.user_id, digest(normalized), now())


def verify_factor_kind(user, data):
    if data.get('recovery_code'):
        return 'recovery' if verify_recovery(user, data['recovery_code']) else None
    for provider in providers():
        if provider.has_factor(user.user_id) and provider.verify_factor(user, data):
            return 'passkey' if provider.__name__.endswith('.passkeys') else 'totp'
    return None


def verify_factor(user, data):
    return bool(verify_factor_kind(user, data))


def recovery_codes(user):
    codes = [secrets.token_hex(16) for _ in range(10)]
    db.replace_recovery(user.user_id, [digest(code) for code in codes])
    return ['-'.join(code[i:i+8] for i in range(0,32,8)) for code in codes]


def browser_binding():
    if 'local_auth_binding' not in session:
        session['local_auth_binding'] = secrets.token_urlsafe(32)
    return session['local_auth_binding']


def session_binding():
    if not has_request_context():
        return ''
    try:
        return get_jwt().get('jti', '')
    except RuntimeError:
        return ''


def require_sensitive_action(user, data, purpose='personal_token.create', *, on_verified=None,
                             before_verify=None, proof_action=None):
    user = bind_snapshot(user.user_id, expected_snapshot(user))
    if not local_user(user):
        raise RoxywiPublicError('Use your identity provider to manage this account')
    if data.get('reauth_token'):
        def consume_proof():
            return consume_challenge(data['reauth_token'], 'reauth:' + purpose, binding=session_binding(),
                verify=lambda actual, payload: actual.user_id == user.user_id and
                    (payload.get('action') is None or payload.get('action') == proof_action),
                on_verified=on_verified)
        if before_verify is None:
            result = consume_proof()
        else:
            with atomic():
                before_verify(bind_snapshot(user.user_id, expected_snapshot(user)))
                result = consume_proof()
        if result:
            return
        raise RoxywiPublicError('Authentication proof expired or was already used')
    expected = user._authentication_snapshot
    password = data.get('password')
    password_matches = isinstance(password, str) and Tools.check_password(password, user.password)[0]
    # The expensive KDF ran without a SQLite writer lock. Bind the checked
    # credential to the original incarnation and epoch again under lock.
    with atomic():
        user = bind_snapshot(user.user_id, expected)
        if before_verify is not None:
            before_verify(user)
        token = issue_challenge(user, 'sensitive:' + purpose, ttl=60)
        def verify(actual, _payload):
            return password_matches and (not has_factor(actual.user_id) or verify_factor(actual, data))
        accepted = consume_challenge(token, 'sensitive:' + purpose, verify=verify, on_verified=on_verified)
    if not accepted:
        raise RoxywiPublicError('Verify your password and configured second factor')


def revoke_sessions(user, event='authentication.reset', external=True):
    expected = getattr(user, '_authentication_snapshot', None)
    with atomic():
        current, row = _locked_account(user.user_id, allow_disabled=True)
        if expected is not None:
            _assert_snapshot(current, row, expected)
        elif has_request_context():
            _assert_snapshot(current, row, expected_snapshot(user))
        db.invalidate_sessions(current.user_id, password_version(current))
        db.delete_challenges(current.user_id)
        record(current.user_id, event, external=external)
        if expected is not None:
            user._authentication_snapshot = _snapshot(current, _state_locked(current))


def assert_unchanged(user, expected_epoch, expected_account=None):
    with atomic():
        current, row = _locked_account(user.user_id)
        if (row.epoch != expected_epoch or expected_account is not None and row.account_id != expected_account or
                password_version(current) != password_version(user)):
            raise RoxywiPublicError('Account security changed; authenticate again')
        return current


def before_password_login(user_params, data, channel='web'):
    expected = user_params.get('_password_proof')
    if not isinstance(expected, dict):
        raise RoxywiPublicError('Authentication snapshot is required; authenticate again')
    with atomic():
        user = bind_snapshot(user_params['user'], expected)
        if not local_user(user):
            user_params.update(login_proof(user, 'ldap'))
            return None
        if has_factor(user.user_id) or enrollment_required(user):
            token = issue_challenge(user, 'login:' + channel, {'group': str(user.group_id), 'next': data.get('next', ''),
                'enrollment': enrollment_required(user)}, binding=browser_binding() if channel == 'web' else '')
            return dict(status='enrollment_required' if enrollment_required(user) else 'mfa_required', challenge=token,
                methods=[p.__name__.split('.')[-1] for p in providers() if p.has_factor(user.user_id)], expires_in=300)
        user_params.update(login_proof(user, 'password'))
    return None


def console_reset(username, reason):
    if reason not in ('lost-device', 'compromise', 'restore'):
        raise RoxywiPublicError('Select an account recovery reason')
    with atomic():
        selected = db.user_by_name(username)
        user, _expected = capture_account(selected.user_id, allow_disabled=True)
    if not local_user(user):
        raise RoxywiPublicError('This account is managed by an identity provider')
    with atomic():
        state(user)
        db.lock_state_row(user.user_id)
        for provider in providers():
            provider.reset(user.user_id)
        db.delete_recovery(user.user_id)
        # Recovery must work even when the external audit queue is unavailable.
        revoke_sessions(user, 'authentication.console_reset.' + reason, external=False)
    return user_epoch(user.user_id)


def rotate_encrypted_state(old_fernet, new_fernet):
    from cryptography.fernet import InvalidToken
    count = 0
    for row in db.all_challenges():
        try:
            plaintext = old_fernet.decrypt(row.payload.encode('ascii'))
        except InvalidToken:
            new_fernet.decrypt(row.payload.encode('ascii'))
            continue
        db.change_challenge_payload(row.token_hash, new_fernet.encrypt(plaintext).decode('ascii'))
        count += 1
    for provider in providers():
        if hasattr(provider, 'rotate_encrypted_state'):
            count += provider.rotate_encrypted_state(old_fernet, new_fernet)
    return count


def update_policy(user, expected_epoch, expected_account, mode, days):
    with atomic():
        rule = lock_policy()
        assert_unchanged(user, expected_epoch, expected_account)
        if not can_manage_policy(user):
            raise RoxywiPublicError('Current administrator permission is required')
        db.update_policy(rule.id, mode=mode, grace_until=now() + days * 86400)
        # Existing sessions and PATs cannot silently retain the previous policy.
        for account in db.all_users(ordered=True):
            state(account)
        db.bump_all_epochs()
        record(user.user_id, 'authentication.policy.changed')
