from threading import Lock
from time import monotonic
from typing import Union

from flask import request, abort, url_for, jsonify, make_response, redirect
from flask_jwt_extended import create_access_token, set_access_cookies, get_jwt
from urllib.parse import urlparse

import app.modules.db.sql as sql
import app.modules.db.user as user_sql
import app.modules.db.service as service_sql
import app.modules.roxywi.common as roxywi_common
import app.modules.roxy_wi_tools as roxy_wi_tools
from app.modules.roxywi import logger
from app.modules.roxywi.exception import RoxywiResourceNotFound


_ACTIVITY_UPDATE_INTERVAL_SECONDS = 60
_last_activity_updates = {}
_last_activity_lock = Lock()


def check_login(user_id: int) -> Union[str, None]:
    if user_id is None:
        return 'login_page'

    try:
        user_sql.get_user_id(user_id)
    except RoxywiResourceNotFound:
        return 'login_page'

    update_user_activity(user_id)


def update_user_activity(user_id: int) -> None:
    """Best-effort, throttled tracking that must never invalidate a login."""
    try:
        ip = request.remote_addr or ''
    except RuntimeError:
        ip = ''

    now = monotonic()
    with _last_activity_lock:
        previous_update = _last_activity_updates.get(user_id)
        if (
            previous_update
            and previous_update['ip'] == ip
            and now - previous_update['time'] < _ACTIVITY_UPDATE_INTERVAL_SECONDS
        ):
            return
        # Mark the attempt before writing so concurrent AJAX requests do not all
        # contend for the same SQLite write lock. A failed attempt is retried on
        # the next interval and does not affect the authenticated request.
        _last_activity_updates[user_id] = {'time': now, 'ip': ip}

    try:
        user_sql.update_last_act_user(user_id, ip)
    except Exception as e:
        logger.warning(
            'Cannot update user activity',
            user_id=user_id,
            client_ip=ip,
            exception=e,
        )


def is_access_permit_to_service(service: str) -> bool:
    service_id = service_sql.select_service_id_by_slug(service)
    claims = roxywi_common.get_jwt_token_claims()
    user_services = user_sql.select_user_services(claims['user_id'])
    if str(service_id) in user_services.split():
        return True
    else:
        return False


def is_admin(level=1, **kwargs):
    if kwargs.get('role_id'):
        role = kwargs.get('role_id')
    else:
        claims = roxywi_common.get_jwt_token_claims()
        user_id = claims['user_id']
        group_id = claims['group']

        try:
            role = user_sql.get_user_role_in_group(user_id, group_id)
        except Exception:
            role = 4
    try:
        return True if int(role) <= int(level) else False
    except Exception:
        return False


def page_for_admin(level=1) -> None:
    if not is_admin(level=level):
        abort(403, 'bad permission')


def _has_login_credentials(login: object, password: object) -> bool:
    """Require non-empty strings without changing the supplied password."""
    return isinstance(login, str) and bool(login) and isinstance(password, str) and bool(password)


def check_in_ldap(user: str, password: str) -> bool:
    # An LDAP bind with an empty password can succeed without authenticating the user.
    if not _has_login_credentials(user, password):
        return False

    import ldap
    import ldap.filter

    server = sql.get_setting('ldap_server')
    port = sql.get_setting('ldap_port')
    ldap_class_search = sql.get_setting('ldap_class_search')
    root_user = sql.get_setting('ldap_user')
    root_password = sql.get_setting('ldap_password')
    ldap_base = sql.get_setting('ldap_base')
    ldap_search_field = sql.get_setting('ldap_search_field')
    ldap_user_attribute = sql.get_setting('ldap_user_attribute')
    ldap_type = sql.get_setting('ldap_type')

    ldap_proto = 'ldap' if ldap_type == "0" else 'ldaps'

    ldap_bind = ldap.initialize('{}://{}:{}/'.format(ldap_proto, server, port))
    try:
        ldap_bind.protocol_version = ldap.VERSION3
        ldap_bind.set_option(ldap.OPT_REFERRALS, 0)

        _ = ldap_bind.simple_bind_s(root_user, root_password)

        criteria = ldap.filter.filter_format("(&(objectClass=%s)(%s=%s))", [ldap_class_search, ldap_user_attribute, user])
        attributes = [ldap_search_field]
        result = ldap_bind.search_s(ldap_base, ldap.SCOPE_SUBTREE, criteria, attributes)
        if not result or not result[0][0]:
            return False

        ldap_bind.simple_bind_s(result[0][0], password)
    except ldap.INVALID_CREDENTIALS:
        return False
    except ldap.SERVER_DOWN:
        raise Exception('error: LDAP server is down')
    except ldap.LDAPError as e:
        if isinstance(e.message, dict) and 'desc' in e.message:
            raise Exception(f'error: {e.message["desc"]}')
        else:
            raise Exception(f'error: {e}')
    else:
        return True


def safe_next_url(next_url: str) -> str:
    if not next_url:
        return url_for('overview.index')
    parsed = urlparse(next_url)
    if parsed.scheme or parsed.netloc:
        return url_for('overview.index')
    if not next_url.startswith('/') or next_url.startswith('//') or next_url.startswith('/\\'):
        return url_for('overview.index')
    return next_url


def do_login(user_params: dict, next_url: str):
    next_url = safe_next_url(next_url)
    redirect_to = f"https://{request.host}{next_url}"

    response = jsonify({"status": "done", "next_url": redirect_to})
    access_token = create_jwt_token(user_params)
    set_access_cookies(response, access_token)

    return response


def build_login_redirect(user_params: dict, next_url: str):
    """Issue the normal Roxy-WI JWT cookies and redirect after browser SSO."""
    from app.modules.authentication import security
    from app.modules.roxywi.exception import RoxywiPublicError
    if any(key not in user_params for key in security.PROOF_FIELDS) or user_params.get('auth_method') != 'oidc':
        raise RoxywiPublicError('Verified identity snapshot is required; authenticate again')
    expected = dict(_user_id=user_params['user'], **{key: user_params[key] for key in ('auth_epoch', 'auth_account', 'credential_version')})
    current = security.bind_snapshot(user_params['user'], expected)
    if str(current.group_id) != str(user_params['group']):
        raise RoxywiPublicError('Account group changed; authenticate again')
    response = make_response(redirect(safe_next_url(next_url)))
    set_access_cookies(response, create_jwt_token(user_params))
    return response


def create_jwt_token(user_params: dict) -> str:
    from app.modules.authentication import security
    additional_claims = {'group': str(user_params['group'])}
    # Group switching preserves the original authentication time and method.
    try:
        previous = get_jwt()
    except RuntimeError:
        previous = {}
    for key in security.PROOF_FIELDS:
        if key in user_params:
            additional_claims[key] = user_params[key]
        elif key in previous:
            additional_claims[key] = previous[key]
    return create_access_token(str(user_params['user']), additional_claims=additional_claims)


def check_user_password(login: str, password: str) -> dict:
    if not _has_login_credentials(login, password):
        raise Exception('There is no login or password')
    from app.modules.authentication import security
    try:
        with security.atomic():
            verified_record = user_sql.get_user_by_username(login)
            user, proof = security.capture_account(verified_record.user_id, allow_disabled=True)
    except RoxywiResourceNotFound:
        logger.authentication_failure()
        raise Exception('ban')
    except Exception as e:
        roxywi_common.logging('Roxy-WI server', f'error: Cannot login user {e}')
        raise Exception('ban')
    if user.enabled == 0:
        raise Exception('Your login is disabled')
    proof_epoch = proof['auth_epoch']
    proof_account = proof['auth_account']
    if user.ldap_user == 1:
        if login == user.username and verified_record.username == user.username and verified_record.ldap_user == user.ldap_user and check_in_ldap(login, password):
            return {'group': str(user.group_id), 'user': user.user_id, 'name': user.username,
                    '_password_epoch': proof_epoch, '_password_account': proof_account,
                    '_password_version': proof['credential_version'], '_password_proof': proof}
        else:
            logger.authentication_failure()
            raise Exception('ban')
    else:
        password_matches, needs_rehash = roxy_wi_tools.Tools.check_password(password, verified_record.password)
        if login == user.username and password_matches:
            if verified_record.username != user.username or verified_record.password != user.password or verified_record.ldap_user != user.ldap_user:
                from app.modules.roxywi.exception import RoxywiPublicError
                raise RoxywiPublicError('Account credentials changed; authenticate again')
            if needs_rehash:
                # An administrator reset or account replacement must win over
                # upgrading the hash of the password we verified earlier.
                with security.atomic():
                    security.assert_unchanged(user, proof_epoch, proof_account)
                    user_sql.rehash_user_password(user, password)
                    user, proof = security.capture_account(user.user_id)
            return {'group': str(user.group_id), 'user': user.user_id, 'name': user.username,
                    '_password_epoch': proof['auth_epoch'], '_password_account': proof['auth_account'],
                    '_password_version': proof['credential_version'], '_password_proof': proof}
        else:
            logger.authentication_failure()
            raise Exception('ban')
