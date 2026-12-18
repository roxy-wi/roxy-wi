"""RFC 6238 using PyOTP; no external service or subscription is consulted."""
import hmac
import re
import sys
import pyotp
from app.modules.db import local_authentication as db
from app.modules.server.ssh import crypt_password, decrypt_password
from app.modules.authentication import security
from app.modules.roxywi.exception import RoxywiPublicError


def has_factor(user_id, *, locking=True):
    return db.totp_row(user_id, locking=locking) is not None


def match_counter(secret, code):
    if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code):
        return None
    counter = security.now() // 30
    generator = pyotp.TOTP(secret, digits=6, interval=30)
    for candidate in (counter, counter - 1, counter + 1):
        if hmac.compare_digest(generator.at(candidate * 30), code):
            return candidate
    return None


def verify_factor(user, data):
    row = db.totp_row(user.user_id)
    if not row:
        return False
    counter = match_counter(decrypt_password(row.secret_encrypted), data.get('otp'))
    if counter is None:
        return False
    return db.advance_totp(user.user_id, counter)


def setup_payload(user):
    secret = pyotp.random_base32()
    return dict(secret=secret, uri=pyotp.TOTP(secret).provisioning_uri(user.username, issuer_name='Roxy-WI'))


def activate(user, payload, code):
    replacing = has_factor(user.user_id)
    if replacing and not payload.get('replace'):
        return False
    counter = match_counter(payload['secret'], code)
    if counter is None:
        return False
    values = dict(secret_encrypted=crypt_password(payload['secret']).decode('ascii'),
                  last_counter=counter, created_at=security.now())
    if replacing:
        db.change_totp(user.user_id, **values)
    else:
        db.create_totp(user.user_id, **values)
    return True


def reset(user_id):
    db.delete_totp(user_id)


def rotate_encrypted_state(old_fernet, new_fernet):
    from cryptography.fernet import InvalidToken
    count = 0
    for row in db.all_totp():
        token = row.secret_encrypted.encode('ascii')
        try:
            plaintext = old_fernet.decrypt(token)
        except InvalidToken:
            new_fernet.decrypt(token)
            continue
        db.change_totp(row.user_id, secret_encrypted=new_fernet.encrypt(plaintext).decode('ascii'))
        count += 1
    return count


def remove(user, expected_epoch, expected_account):
    with security.atomic():
        security.assert_unchanged(user, expected_epoch, expected_account)
        other_factor = any(p.has_factor(user.user_id) for p in security.providers() if p is not sys.modules[__name__])
        if security.policy_applies(user) and not other_factor:
            raise RoxywiPublicError('The active policy requires at least one authentication factor')
        reset(user.user_id)
        if not other_factor:
            db.delete_recovery(user.user_id)
        security.revoke_sessions(user, 'authentication.totp.removed')
