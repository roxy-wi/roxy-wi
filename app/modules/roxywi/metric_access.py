"""Access checks for metric requests and long-lived chart streams."""
from functools import wraps
from ipaddress import IPv6Address

from flask import abort, request
from flask_jwt_extended import get_jwt
from flask_jwt_extended.exceptions import JWTExtendedException
from jwt.exceptions import InvalidTokenError
from werkzeug.exceptions import HTTPException

from app.modules.db import server as server_sql, service as service_sql, user as user_sql
from app.modules.db.db_model import Server, UserGroups
from app.modules.roxywi import common, logger
from app.modules.roxywi.exception import RoxywiResourceNotFound


def principal(*, revalidate=False):
    """Revalidate the credential and active membership without UI inventory."""
    # The blueprint has verified the initial request; streaming polls must
    # explicitly revalidate the credential against live state.
    claims = common.get_jwt_token_claims() if revalidate else get_jwt()
    try:
        user = user_sql.get_user_id(claims['user_id'])
    except RoxywiResourceNotFound:
        abort(403)
    group = int(claims['group'])
    if not user.enabled or (claims.get('credential_type') != 'pat' and int(user.group_id) != group):
        abort(403)
    if not UserGroups.select().where(
        (UserGroups.user_id == user.user_id) & (UserGroups.user_group_id == group)
    ).exists():
        abort(403)
    return group, set(user.user_services.split())


def registered_server(address, group, server_id=None):
    """Preserve exact registered spelling; resolve only unambiguous IPv6 aliases."""
    try:
        server = server_sql.get_server_by_ip(address)
    except RoxywiResourceNotFound:
        # Match IPv6 aliases only on initial requests, never on every stream
        # sample. An exact registry key takes precedence. Ambiguous aliases
        # cannot establish identity, even when one record is in the caller's group.
        try:
            if '%' in address:
                raise ValueError
            identity = IPv6Address(address)
        except ValueError:
            abort(403)
        matched = []
        for record in Server.select(Server.server_id, Server.ip).where(Server.ip.contains(':')):
            try:
                if '%' not in record.ip and IPv6Address(record.ip) == identity:
                    matched.append(record)
            except ValueError:
                continue
        if len(matched) != 1:
            abort(403)
        server = server_sql.get_server(matched[0].server_id)
        if server.ip != matched[0].ip:
            abort(403)
    if int(server.group_id) != group or (server_id is not None and server.server_id != server_id):
        abort(403)
    return server


def route_address():
    """Use the original address after route validation, as in config routes."""
    address = request.view_args['server_ip']
    if not isinstance(address, str) or '%' in address:
        abort(400)
    return address


def service_access(service, server, permissions, *, waf_category=True):
    if service == 'waf' and waf_category:
        services = [proxy for proxy in ('haproxy', 'nginx') if getattr(server, proxy)]
    elif service in ('haproxy', 'nginx', 'apache', 'keepalived', 'cluster', 'udp', 'waf'):
        services = [service]
    else:
        abort(405, 'Wrong service')
    if not any(str(service_sql.select_service_id_by_slug(proxy)) in permissions for proxy in services):
        abort(403)


def report_failure(exc):
    # Database exceptions can include SQL or credentials; log only the class.
    logger.error('Metric authorization or collection failed', error_type=type(exc).__name__)


def guarded(fn):
    @wraps(fn)
    def view(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (HTTPException, JWTExtendedException, InvalidTokenError):
            raise
        except Exception as exc:
            report_failure(exc)
            abort(500, 'Unable to load metrics')
    return view
