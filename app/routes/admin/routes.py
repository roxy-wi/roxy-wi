import pytz
from flask import render_template, g, jsonify, abort, make_response, request
from flask_jwt_extended import jwt_required
from pydantic import ValidationError
from werkzeug.exceptions import BadRequest, UnsupportedMediaType

from app import scheduler
from app.routes.admin import bp
import app.modules.db.sql as sql
import app.modules.db.user as user_sql
import app.modules.db.group as group_sql
import app.modules.db.server as server_sql
import app.modules.db.service as service_sql
import app.modules.db.roxy as roxy_sql
from app.middleware import get_user_params
import app.modules.roxywi.roxy as roxy
import app.modules.roxywi.auth as roxywi_auth
import app.modules.roxywi.common as roxywi_common
from app.modules.oidc.access import is_oidc_available
import app.modules.tools.common as tools_common
from app.modules.tools.updates import get_update_services
from app.modules.tools.diagnostics import WORKER_SERVICES, service_diagnostics
import app.modules.server.ssh as ssh_mod
from app.views.admin.views import SettingsView
from app.modules.roxywi.exception import RoxywiPermissionError, RoxywiValidationError, RoxywiConflictError
from app.modules.roxywi.class_models import ToolActionRequest, ToolInstallRequest
from app.modules.subscription.access import (
    MANAGED_SERVICES,
    MANAGED_SERVICE_TOOLS,
    require_feature,
)
from app.modules.roxywi.error_handler import safe_error_message


def _managed_service_access_error(service: str, action: str):
    if service not in MANAGED_SERVICE_TOOLS or action == 'stop':
        return None
    try:
        require_feature(MANAGED_SERVICES)
    except RoxywiPermissionError as exc:
        return jsonify({'status': 'failed', 'error': exc.public_message}), 403
    return None

bp.add_url_rule(
    '/settings/<any(main, haproxy, nginx, apache, keepalived, rabbitmq, ldap, monitoring, mail, logs):section>',
    view_func=SettingsView.as_view('settings'),
    methods=['GET', 'POST']
)


@bp.before_request
@jwt_required()
def before_request():
    """ Protect all the admin endpoints. """
    pass


@bp.route('')
@get_user_params()
def admin():
    roxywi_auth.page_for_admin(level=2)
    user_group = roxywi_common.get_user_group(id=1)
    if g.user_params['role'] == 1:
        users = user_sql.select_users()
        servers = server_sql.select_servers()
        sshs = ssh_mod.admin_credentials()
    else:
        users = user_sql.select_users(group=user_group)
        servers = roxywi_common.get_dick_permit(virt=1, disable=0, only_group=1)
        sshs = ssh_mod.admin_credentials(group_id=user_group)

    user_subscription = roxywi_common.return_user_subscription()
    g.oidc_available = is_oidc_available(user_subscription)
    memberships = {}
    for membership in user_sql.select_users_roles():
        memberships.setdefault(membership.user_id, {})[membership.user_group_id] = membership.user_role_id
    kwargs = {
        'lang': g.user_params['lang'],
        'users': users,
        'groups': group_sql.select_groups(),
        'group': roxywi_common.get_user_group(id=1),
        'sshs': sshs,
        'servers': servers,
        'roles': sql.select_roles(),
        'ldap_enable': sql.get_setting('ldap_enable'),
        'services': service_sql.select_services(),
        'user_subscription': user_subscription,
        'memberships': memberships,
        'tool_install_options': dict(
            local=tools_common.supports_local_tool_install(), versions=tools_common.tool_container_versions(),
            servers=[dict(id=s.server_id, name=s.hostname, address=s.ip)
                     for s in tools_common.installation_servers()]
        ) if g.user_params['role'] == 1 else {},
    }

    return render_template('admin.html', **kwargs)


@bp.route('/tools')
def show_tools():
    roxywi_auth.page_for_admin()
    versions = roxy.versions()
    services = get_update_services()
    lang = roxywi_common.get_user_lang_for_flask()

    response = make_response(render_template(
        'ajax/load_services.html', services=services, versions=versions, lang=lang,
        package_deployment=roxy.deployment_mode() == 'package',
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/tools/<service>/diagnostics')
def worker_diagnostics(service):
    roxywi_auth.page_for_admin()
    if not roxywi_common.check_user_group_for_flask():
        abort(403)
    if service not in WORKER_SERVICES:
        abort(404)
    response = make_response(render_template(
        'ajax/service_diagnostics.html', diagnostics=service_diagnostics(service),
        lang=roxywi_common.get_user_lang_for_flask(),
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.post('/tools/update/<service>')
@get_user_params()
def update_tools(service):
    roxywi_auth.page_for_admin()

    access_error = _managed_service_access_error(service, 'update')
    if access_error is not None:
        return access_error

    component = service.removeprefix('roxy-wi-')
    if tools_common.tool_category(service) == 'distributed' or service == 'roxy-wi-keep_alive':
        return _queue_tool_operation(component, 'install')

    try:
        return tools_common.update_roxy_wi(service)
    except RoxywiValidationError as error:
        return jsonify(error=error.public_message), 502
    except Exception as e:
        return jsonify(error=safe_error_message(e)), 500


def _queue_tool_operation(component, stage):
    try:
        model = ToolInstallRequest if stage == 'install' else ToolActionRequest
        body = _tool_install_request(component, model)
        task_id = tools_common.queue_tool_operation(body, stage)
        return jsonify(status='accepted', tasks_ids=[task_id]), 202
    except RoxywiConflictError as error:
        return jsonify(error_code=error.public_message), 409
    except RoxywiValidationError as error:
        return jsonify(error_code=error.public_message), 400


def _tool_install_request(component=None, model=ToolInstallRequest):
    """Validate installation options without exposing submitted credentials."""
    try:
        data = request.get_json() if request.data else {}
        if component is not None:
            if not isinstance(data, dict) or data.get('component', component) != component:
                raise RoxywiValidationError('invalid_configuration')
            data = {**data, 'component': component}
        return model.model_validate(data)
    except (ValidationError, BadRequest, UnsupportedMediaType):
        raise RoxywiValidationError('invalid_configuration') from None


@bp.post('/tools/install/check')
@get_user_params()
def check_tool_installation():
    roxywi_auth.page_for_admin()
    try:
        body = _tool_install_request()
        # Stopping an existing worker remains available after plan expiry.
        if request.args.get('action') != 'stop' or body.component == 'keep_alive':
            require_feature(MANAGED_SERVICES)
        return jsonify(tools_common.inspect_tool(body))
    except (RoxywiValidationError, RuntimeError) as error:
        return jsonify(error_code=tools_common.tool_install_error(error)), 400


@bp.post('/tools/action/<service>/<any(start, stop, restart):action>')
@get_user_params()
def action_tools(service, action):
    roxywi_auth.page_for_admin()

    tools = roxy_sql.get_all_tools()
    if service not in tools:
        return 'error: Unknown Roxy-WI service', 404
    if service == 'roxy-wi-web':
        return 'warning: Manage the Roxy-WI web process through systemd, Compose or Kubernetes.'

    access_error = _managed_service_access_error(service, action)
    if access_error is not None:
        return access_error

    if tools_common.tool_category(service) == 'distributed':
        return _queue_tool_operation(service.removeprefix('roxy-wi-'), action)

    result = roxy.action_service(action, service)
    if result.startswith('error:'):
        return jsonify({'status': 'failed', 'error': result.removeprefix('error: ')}), 500
    return result


@bp.post('/update/check')
def check_update():
    roxywi_auth.page_for_admin()
    scheduler.run_job('check_new_version')
    return 'ok'


@bp.get('/settings')
@get_user_params()
def get_settings():
    kwargs = {
        'lang': g.user_params['lang'],
        'settings': sql.get_setting('', all=1, group_id=g.user_params['group_id']),
        'timezones': pytz.all_timezones,
    }
    return render_template('include/admin_settings.html', **kwargs)
