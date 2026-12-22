import json

from flask import g, jsonify, render_template, request
from flask_jwt_extended import jwt_required, get_jwt

from app.routes.user import bp
import app.modules.common.common as common
import app.modules.roxywi.user as roxywi_user
import app.modules.roxywi.auth as roxywi_auth
import app.modules.roxywi.common as roxywi_common
import app.modules.roxywi.access as roxywi_access
import app.modules.db.user as user_sql
from app.middleware import get_user_params
from app.modules.roxywi.class_models import BaseResponse, ErrorResponse
from app.views.user.views import AdminUserView, UserGroupView
from app.modules.roxywi.error_handler import safe_error_message


def register_api_with_group(view, endpoint, url_beg, url_end, pk='user_id', pk_type='int', pk_end='group_id', pk_type_end='int'):
    view_func = view.as_view(endpoint)
    bp.add_url_rule(f'/<{pk_type}:{pk}>/{url_end}', view_func=view_func, methods=['GET'])
    bp.add_url_rule(f'/<{pk_type}:{pk}>/{url_end}/<{pk_type_end}:{pk_end}>', view_func=view_func, methods=['PUT', 'DELETE', 'POST', 'PATCH'])


def register_api(view, endpoint, url, pk='listener_id', pk_type='int'):
    view_func = view.as_view(endpoint)
    bp.add_url_rule(url, view_func=view_func, methods=['POST'])
    bp.add_url_rule(f'{url}/<{pk_type}:{pk}>', view_func=view_func, methods=['GET', 'PUT', 'DELETE'])


register_api(AdminUserView, 'user', '', 'user_id')
register_api_with_group(UserGroupView, 'user_group', '', 'groups')


@bp.before_request
@jwt_required()
def before_request():
    """ Protect all the admin endpoints. """
    pass


@bp.get('/settings')
@jwt_required(locations=['cookies'])
@get_user_params()
def settings_page():
    """Render the account preferences with the current user's group memberships."""
    groups = user_sql.select_user_groups_with_names(g.user_params['user_id'])
    return render_template(
        'user_preferences.html', lang=g.user_params['lang'], groups=groups,
    ), {'Cache-Control': 'no-store'}


@bp.route('/ldap/<username>')
def get_ldap_email(username):
    roxywi_auth.page_for_admin(level=2)

    try:
        user = roxywi_user.get_ldap_email(username)
        return jsonify({'status': 'ldap', 'user': user})
    except Exception as e:
        return roxywi_common.handle_json_exceptions(e, 'Cannot get LDAP email')


@bp.post('/password')
@get_user_params()
def update_user_its_password():
    password = request.json.get('pass')

    try:
        roxywi_user.update_user_password(password, g.user_params['user_id'])
        return BaseResponse().model_dump(mode='json')
    except Exception as e:
        return ErrorResponse(error=safe_error_message(e)).model_dump(mode='json'), 501


@bp.post('/password/<int:user_id>')
@get_user_params()
def update_user_password(user_id):
    if user_id != int(g.user_params['user_id']) and g.user_params['role'] != 1:
        raise PermissionError("Insufficient permissions to update another user's password")

    password = request.json.get('pass')

    try:
        roxywi_user.update_user_password(password, user_id)
        return BaseResponse().model_dump(mode='json')
    except Exception as e:
        return ErrorResponse(error=safe_error_message(e)).model_dump(mode='json'), 501


@bp.route('/services/<int:user_id>', methods=['GET', 'POST'])
@get_user_params()
def show_user_services(user_id):
    try:
        roxywi_common.is_user_has_access_to_its_group(user_id)
        if request.method == 'POST':
            roxywi_auth.page_for_admin(level=2)
            roxywi_access.ensure_user_management(g.user_params, user_id)
        elif int(g.user_params['role']) != 1:
            target_role = user_sql.get_user_role_in_group(user_id, g.user_params['group_id'])
            roxywi_access.ensure_target_role(g.user_params['role'], target_role)
    except Exception as e:
        return roxywi_common.handle_json_exceptions(e, 'Cannot manage user services'), 403
    if request.method == 'GET':
        return roxywi_user.get_user_services(user_id)
    else:
        json_data = request.get_json()
        user = json_data['username']
        user_services = json_data['services']
        try:
            roxywi_user.change_user_services(user, user_id, user_services)
            return jsonify({'status': 'updated'})
        except Exception as e:
            return roxywi_common.handle_json_exceptions(e, 'Cannot change user services')


@bp.route('/group', methods=['GET', 'PUT'])
def get_current_group():
    claims = get_jwt()
    group_id = claims['group']
    user_id = claims['user_id']
    if request.method == 'GET':
        return roxywi_user.get_user_active_group(group_id, user_id)
    elif request.method == 'PUT':
        return roxywi_user.change_user_active_group(group_id, user_id)


@bp.post('/groups/save')
@get_user_params()
def change_user_groups_and_roles():
    roxywi_auth.page_for_admin(level=1)
    groups_and_roles = request.json

    return roxywi_user.save_user_group_and_role(groups_and_roles, g.user_params)
