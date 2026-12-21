"""Request intent and HTTP result, separate from domain/worker completion."""
from uuid import uuid4

from flask import g, has_request_context, jsonify, request
from flask_jwt_extended import get_jwt

from app.modules.audit import events
from app.modules.db.db_model import User
from app.modules.roxywi import logger


# These POST handlers read charts/metrics rather than change managed state.
# Unknown POST endpoints continue to be audited by default.
_READ_ONLY_POST_ENDPOINTS = frozenset({
    'metric.chart_snapshot', 'metric.metrics_cpu', 'metric.metrics_ram',
    'metric.show_metric', 'metric.show_http_metric',
    'passkeys.management_check', 'passkeys.register_status',
})


def _login_request():
    return request.endpoint in {'login_page', 'api.do_login'} and request.method == 'POST'


def _actor():
    try:
        # The earlier global authentication guard already verified this request.
        # Reuse its request-local principal rather than swallowing a second
        # verification/storage failure as if this were an anonymous operation.
        claims = get_jwt()
    except RuntimeError:
        return None, None
    if not claims:
        return None, None
    return int(claims['user_id']), int(claims['group'])


def _personal_token_write():
    return (request.endpoint, request.method) in {
        ('user.personal_token_create', 'POST'), ('user.personal_token_revoke', 'DELETE'),
    }


def _local_credential_write():
    return (request.endpoint, request.method) in {
        ('passkeys.register_finish', 'POST'), ('passkeys.register_options', 'POST'),
        ('passkeys.remove', 'POST'), ('passkeys.reauth_finish', 'POST'),
        ('passkeys.factor_options', 'POST'), ('passkeys.login_finish', 'POST'),
        ('passkeys.enrollment_options', 'POST'), ('passkeys.enrollment_finish', 'POST'),
        ('local_auth.recovery_regenerate', 'POST'),
        ('local_auth.reauthenticate', 'POST'), ('local_auth.policy_update', 'POST'),
        ('local_totp.totp_setup', 'POST'), ('local_totp.totp_remove', 'DELETE'),
        ('local_totp.totp_confirm', 'POST'), ('local_totp.enrollment_start', 'POST'),
    }


def record_result(status):
    """Record the result with the original intent ID, optionally inside a domain transaction."""
    context = getattr(g, 'audit_context', None) if has_request_context() else None
    if context is not None:
        user_id, group_id, details = context
        events.record('request.finished', 'accepted' if status < 400 else 'denied',
                      user_id=user_id, group_id=group_id, source_ip=request.remote_addr,
                      details={**details, 'http_status': status}, force=True)


def install(app):
    @app.before_request
    def audit_request_intent():
        if request.method in {'GET', 'HEAD', 'OPTIONS'} or _login_request():
            return None
        if request.method == 'POST' and request.endpoint in _READ_ONLY_POST_ENDPOINTS:
            return None
        if (request.endpoint or '').startswith('admin.audit_'):
            return None  # Domain audit uses the reserved recovery allowance.
        try:
            if not events.enabled():
                return None
            user_id, group_id = _actor()
            if user_id is None:
                return None
            request_id = str(uuid4())
            details = {'request_id': request_id, 'method': request.method,
                       'route': request.url_rule.rule if request.url_rule else '-',
                       'token_id': getattr(g, 'personal_token_id', None)}
            events.record('request.started', 'requested', user_id=user_id, group_id=group_id,
                          source_ip=request.remote_addr, details=details,
                          use_recovery_reserve=(request.endpoint, request.method) ==
                          ('user.personal_token_revoke', 'DELETE'))
            g.audit_context = (user_id, group_id, details)
        except Exception:
            logger.error('Audit storage unavailable before request execution')
            failed = jsonify(error='Audit storage unavailable; operation was not started')
            if _personal_token_write() or _local_credential_write():
                failed.headers['Cache-Control'] = 'no-store'
            return failed, 503

    @app.after_request
    def audit_request_result(response):
        if _login_request():
            try:
                if not events.enabled():
                    return response
                data = request.get_json(silent=True)
                data = data if isinstance(data, dict) else {}
                result = response.get_json(silent=True) or {}
                succeeded = response.status_code == 200 and (result.get('status') == 'done' or 'access_token' in result)
                pending = result.get('status') in {'mfa_required', 'enrollment_required'} or result.get('mfa_required') is True
                user = User.get_or_none(User.username == str(data.get('login', ''))[:256]) if succeeded else None
                events.record('auth.login', 'succeeded' if succeeded else 'pending' if pending else 'failed',
                              user_id=user.user_id if user else None, group_id=int(user.group_id) if user else None,
                              source_ip=request.remote_addr,
                              details={'method': request.method, 'route': request.url_rule.rule,
                                       'http_status': response.status_code}, force=succeeded or pending)
            except Exception:
                logger.error('Audit login result could not be recorded')
                failed = jsonify(error='Audit result could not be recorded; sign in again')
                failed.status_code = 503
                return failed
        context = getattr(g, 'audit_context', None)
        committed = (_personal_token_write() and getattr(g, 'personal_token_audit_committed', False)
                     or _local_credential_write() and getattr(g, 'local_credential_audit_committed', False))
        if context and not committed:
            details = context[2]
            try:
                record_result(response.status_code)
            except Exception:
                logger.error('Audit request result could not be recorded', request_id=details['request_id'])
                if (_personal_token_write() or _local_credential_write()) and response.status_code >= 400:
                    # Credential writes already rolled back; preserve the accurate error.
                    return response
                failed = jsonify(error='Audit result recording failed; the operation may have completed',
                                 request_id=details['request_id'])
                failed.status_code = 503
                return failed
        return response
