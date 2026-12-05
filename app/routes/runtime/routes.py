from typing import Union

from flask import render_template, request, g
from flask_jwt_extended import jwt_required
from flask_pydantic import validate
from pydantic import IPvAnyAddress

from app.routes.runtime import bp
from app.middleware import check_services, get_user_params, page_for_admin
import app.modules.common.common as common
import app.modules.config.runtime as runtime
import app.modules.db.server as server_sql
import app.modules.service.haproxy as service_haproxy
import app.modules.roxywi.common as roxywi_common
from app.modules.roxywi.class_models import DomainName, EscapedString
from app.modules.roxywi.error_handler import safe_error_message
from app.modules.service import runtime_console


@bp.before_request
@jwt_required()
@get_user_params()
@page_for_admin(level=3)
def before_request():
    """ Protect all the admin endpoints. """
    roxywi_common.require_request_server_access()


@bp.route('', defaults={'service': 'haproxy'})
@check_services
@get_user_params()
def runtimeapi(service):
    return render_template('runtimeapi.html', lang=g.user_params['lang'])


@bp.route('/backends/<int:server_ip>')
@bp.route('/backends/<server_ip>')
@validate()
def show_backends(server_ip: Union[int, IPvAnyAddress, DomainName]):
    if isinstance(server_ip, int):
        server = server_sql.get_server(server_ip)
        server_ip = server.ip
    try:
        return runtime.show_backends(str(server_ip))
    except Exception as e:
        return 'error: ' + safe_error_message(e)


@bp.route('/action/<server_ip>', methods=['POST'], defaults={'service': 'haproxy'})
@check_services
@validate()
def action(server_ip: Union[IPvAnyAddress, DomainName], service: str):
    if request.is_json:
        body = request.get_json()
        try:
            if not isinstance(body, dict) or body.get('save', False) is not False:
                raise runtime_console.ConsoleError('invalid_command', 400)
            command = runtime_console.validate_command(body.get('command'))
            output = runtime_console.Console(str(server_ip)).execute(command)
            result = {'output': output, 'table': runtime_console.result_table(command, output)}
            return result, 200, {'Cache-Control': 'no-store'}
        except runtime_console.ConsoleError as exc:
            return {'code': exc.code, 'detail': exc.detail}, exc.status

    enable = request.form.get('servaction', '')
    backend = request.form.get('servbackend', '')
    common.checkAjaxInput(enable)
    common.checkAjaxInput(backend)
    if request.form.get('save') == 'on':
        return roxywi_common.text_response('Saving backend server state is no longer supported.'), 400

    try:
        output = service_haproxy.runtime_command(str(server_ip), enable, backend)
    except Exception as e:
        output = 'error: ' + safe_error_message(e)
    return roxywi_common.text_response(output)


@bp.get('/suggestions/<server_ip>', defaults={'service': 'haproxy'})
@check_services
@validate()
def suggestions(server_ip: Union[IPvAnyAddress, DomainName], service: str):
    try:
        values = runtime_console.suggestions(runtime_console.Console(str(server_ip)), request.args.get('kind'))
        return {'suggestions': values}, 200, {'Cache-Control': 'no-store'}
    except runtime_console.ConsoleError as exc:
        return {'code': exc.code, 'detail': exc.detail}, exc.status


@bp.route('/list/<server_ip>')
@validate()
def get_lists(server_ip: Union[IPvAnyAddress, DomainName]):
    try:
        return runtime.list_of_lists(str(server_ip))
    except Exception as e:
        return 'error: ' + safe_error_message(e)


@bp.route('/list/<server_ip>/<int:list_id>/<color>/<list_name>')
@validate()
def get_list(server_ip: Union[IPvAnyAddress, DomainName], list_id: int, color: EscapedString, list_name: EscapedString):
    try:
        return runtime.show_lists(str(server_ip), list_id, color, list_name)
    except Exception as e:
        return 'error: ' + safe_error_message(e)


@bp.route('/list/delete', methods=['POST'])
def delete_ip_from_list():
    ip_id = common.checkAjaxInput(request.form.get('list_ip_id_for_delete'))
    ip = request.form.get('list_ip_for_delete')
    serv = common.is_ip_or_dns(request.form.get('serv'))
    list_id = common.checkAjaxInput(request.form.get('list_id_for_delete'))
    list_name = common.checkAjaxInput(request.form.get('list_name'))

    try:
        return runtime.delete_ip_from_list(serv, ip_id, ip, list_id, list_name)
    except Exception as e:
        return 'error: ' + safe_error_message(e)


@bp.route('/list/add', methods=['POST'])
def add_ip_to_list():
    ip = request.form.get('list_ip_for_add')
    serv = common.is_ip_or_dns(request.form.get('serv'))
    list_id = common.checkAjaxInput(request.form.get('list_id_for_add'))
    list_name = common.checkAjaxInput(request.form.get('list_name'))

    try:
        return runtime.add_ip_to_list(serv, ip, list_id, list_name)
    except Exception as e:
        return 'error: ' + safe_error_message(e)
