import os
import tempfile
from pathlib import Path
from typing import Optional, Union
from shlex import quote

from flask import render_template, request, g, jsonify
from flask_jwt_extended import jwt_required, get_jwt
from flask_pydantic import validate
from pydantic import IPvAnyAddress

from app.routes.config import bp
import app.modules.db.sql as sql
import app.modules.db.config as config_sql
import app.modules.db.server as server_sql
import app.modules.db.service as service_sql
from app.middleware import check_services, get_user_params, page_for_admin
import app.modules.common.common as common
import app.modules.roxywi.auth as roxywi_auth
import app.modules.roxywi.common as roxywi_common
import app.modules.config.config as config_mod
import app.modules.config.common as config_common
import app.modules.config.deployment_policy as deployment_policy
import app.modules.config.section as section_mod
import app.modules.service.haproxy as service_haproxy
import app.modules.service.nginx as service_nginx
import app.modules.server.server as server_mod
from app.views.service.views import ServiceConfigView, ServiceConfigVersionsView, ServiceConfigList
from app.modules.roxywi.class_models import DataStrResponse, DomainName
from app.modules.common.common_classes import SupportClass
from app.modules.roxywi.exception import RoxywiPermissionError
from app.modules.config.path_tokens import decode_file_path
from app.modules.roxywi.error_handler import safe_error_message

bp.add_url_rule('/<service>/<server_id>', view_func=ServiceConfigView.as_view('config_view_ip'), methods=['POST'])
bp.add_url_rule('/<service>/<server_id>/versions', view_func=ServiceConfigVersionsView.as_view('config_version'), methods=['DELETE'])
bp.add_url_rule('/<service>/<server_id>/files', view_func=ServiceConfigList.as_view('config_file_list'), methods=['GET'])
bp.add_url_rule('/<service>/<int:server_id>/files', view_func=ServiceConfigList.as_view('config_file_list_id'), methods=['GET'])


@bp.before_request
@jwt_required()
@get_user_params()
@page_for_admin(level=3)
def before_request():
    """ Protect all the admin endpoints. """
    roxywi_common.require_request_server_access()


@bp.post('/<service>/<server_id>/validate')
@check_services
def validate_candidate(service, server_id):
    """Validate editor contents without changing the active configuration.
    ---
    tags:
      - Service config
    parameters:
      - in: path
        name: service
        required: true
        type: string
      - in: path
        name: server_id
        required: true
        type: string
      - in: body
        name: body
        required: true
        schema:
          type: object
          required: [config]
          properties:
            config:
              type: string
            file_path:
              type: string
    responses:
      200:
        description: Candidate is valid
      400:
        description: Candidate is invalid or malformed
    """
    body = request.get_json(silent=True) or {}
    candidate = body.get('config')
    file_path = body.get('file_path')
    if not isinstance(candidate, str):
        return jsonify({'status': 'failed', 'error': 'config must be a string'}), 400
    if len(candidate.encode('utf-8')) > 10 * 1024 * 1024:
        return jsonify({'status': 'failed', 'error': 'config is too large'}), 413

    try:
        server_ip = SupportClass(False).return_server_ip_or_id(server_id)
    except Exception as exc:
        return roxywi_common.handler_exceptions_for_json_data(exc, 'Cannot find the server')

    suffix = f'.{config_common.get_file_format(service)}'
    candidate_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', prefix='roxywi-validate-', suffix=suffix, delete=False
        ) as candidate_file:
            candidate_file.write(candidate)
            candidate_path = candidate_file.name
        result = config_mod.validate_candidate_config(
            server_ip, candidate_path, service, config_file_name=file_path
        )
        return jsonify({'status': 'success', 'data': result})
    except Exception as exc:
        return roxywi_common.handler_exceptions_for_json_data(exc, f'Cannot validate {service} configuration')
    finally:
        if candidate_path:
            Path(candidate_path).unlink(missing_ok=True)


@bp.route('/<service>/show', methods=['POST'])
@check_services
@get_user_params()
def show_config(service):
    config_file_name = request.json.get('config_file_name')
    configver = request.json.get('configver')
    server_ip = request.json.get('serv')
    server_ip = common.is_ip_or_dns(server_ip)
    claims = get_jwt()
    edit_section = request.json.get('edit_section')

    try:
        data = config_mod.show_config(server_ip, service, config_file_name, configver, claims, edit_section)
        return DataStrResponse(data=data).model_dump(mode='json'), 200
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(e, '')


@bp.route('/<service>/show-files', methods=['POST'])
@check_services
def show_config_files(service):
    server_ip = request.form.get('serv')
    server_ip = common.is_ip_or_dns(server_ip)
    config_file_name = request.form.get('config_file_name')
    edit_mode = request.form.get('edit_mode') == '1'

    if config_file_name and '..' in config_file_name:
        return jsonify({'error': 'error: .. is not allowed'})

    try:
        return config_mod.show_config_files(server_ip, service, config_file_name, edit_mode=edit_mode)
    except Exception as e:
        return f'error: {safe_error_message(e)}'


@bp.route('/<service>/find-in-config', methods=['POST'])
@check_services
def find_in_config(service):
    server_ip = common.is_ip_or_dns(request.form.get('serv'))
    finding_words = request.form.get('words', '')
    if not finding_words or '\x00' in finding_words:
        return 'error: Enter valid search text', 400
    log_path = sql.get_setting(service + '_dir')
    log_path = common.return_nice_path(log_path)
    extension = config_common.get_file_format(service)
    commands = f'sudo grep -F -r -n -C 2 --include={quote("*." + extension)} -e {quote(finding_words)} -- {quote(log_path)}'
    try:
        return_find = server_mod.ssh_command(server_ip, commands, raw=1)
        return_find = config_mod.show_finding_in_config(return_find, grep=finding_words)
    except Exception as e:
        return 'error: ' + safe_error_message(e)

    if 'error: ' in return_find:
        return return_find

    return return_find


@bp.route('/<service>/', defaults={'serv': None, 'edit': None, 'config_file_name': None, 'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/<edit>/', defaults={'config_file_name': None, 'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/show', defaults={'edit': None, 'config_file_name': None, 'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/show/<config_file_name>', defaults={'edit': None, 'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/show-files', endpoint='config_files_page', defaults={'edit': None, 'config_file_name': None, 'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/<edit>/<config_file_name>', defaults={'new': None}, methods=['GET', 'POST'])
@bp.route('/<service>/<serv>/<edit>/<config_file_name>/<new>', methods=['GET', 'POST'])
@check_services
@get_user_params(0)
def config(service, serv, edit, config_file_name, new):
    config_read = ""
    cfg = ""
    error = ""
    is_restart = ''
    is_serv_protected = ''
    new_config = new
    remote_config_path = ''
    try:
        if config_file_name and config_file_name != 'undefined':
            remote_config_path = decode_file_path(config_file_name)
        elif service in ('haproxy', 'nginx', 'apache', 'keepalived'):
            remote_config_path = str(sql.get_setting(f'{service}_config_path') or '')
        if serv:
            remote_config_path = config_common.resolve_viewer_path(service, remote_config_path)
    except ValueError as exc:
        return jsonify({'status': 'failed', 'error': safe_error_message(exc)}), 400

    deployment_mode = deployment_policy.DEFAULT_MODE
    if serv and service in deployment_policy.SERVICES:
        roxywi_common.check_is_server_in_group(serv)
        deployment_mode = deployment_policy.get_mode(
            server_sql.get_server_by_ip(serv).group_id, service
        )

    if serv and edit and new_config is None:
        is_serv_protected = server_sql.is_serv_protected(serv)
        server_id = server_sql.get_server_by_ip(serv).server_id
        is_restart = service_sql.select_service_setting(server_id, service, 'restart')
        cfg = config_mod.return_cfg(service, serv, config_file_name)

        try:
            error = config_mod.get_config(serv, cfg, service=service, config_file_name=config_file_name)
        except Exception as e:
            return f'error: Cannot download config: {safe_error_message(e)}'

        try:
            roxywi_common.logging(serv, f" {service.title()} config has been opened")
        except Exception:
            pass

        try:
            conf = open(cfg, "rb")
            config_read = conf.read()
            config_read = config_read.decode('utf-8')
            conf.close()
        except IOError as e:
            return f'Cannot read imported config file {safe_error_message(e)}', 200

        Path(cfg).replace(f'{cfg}.old')

    if new_config is not None:
        config_read = ' '

    kwargs = {
        'serv': serv,
        'aftersave': '',
        'config': config_read,
        'cfg': cfg,
        'stderr': '',
        'error': error,
        'service': service,
        'is_restart': is_restart,
        'config_file_name': config_file_name,
        'remote_config_path': remote_config_path,
        'is_serv_protected': is_serv_protected,
        'service_desc': service_sql.select_service(service),
        'user_subscription': roxywi_common.return_user_subscription(),
        'direct_deployment_allowed': deployment_mode in ('both', 'direct'),
        'change_center_creation_allowed': deployment_mode in ('both', 'change_center'),
        'lang': g.user_params['lang']
    }

    return render_template('config.html', **kwargs)


def _authorized_config_server():
    # Pydantic validates the address but may normalize its spelling. Use the
    # original route argument to resolve the authorized managed server.
    return roxywi_common.require_server_access(request.view_args['server_ip'])


@bp.route('/versions/<service>', defaults={'server_ip': None}, methods=['GET'])
@bp.route('/versions/<service>/<server_ip>', methods=['GET'])
@check_services
@get_user_params(disable=1)
@validate()
def versions(service, server_ip: Optional[Union[IPvAnyAddress, DomainName]] = None):
    server_ip = _authorized_config_server().ip if server_ip is not None else ''
    roxywi_auth.page_for_admin(level=3)

    kwargs = {
        'serv': server_ip,
        'service': service,
        'lang': g.user_params['lang']
    }
    return render_template('delver.html', **kwargs)


@bp.route('/version/<service>/list', methods=['POST'])
@check_services
def list_of_version(service):
    server_ip = common.is_ip_or_dns(request.form.get('serv'))
    config_ver = common.checkAjaxInput(request.form.get('configver'))
    for_delver = common.checkAjaxInput(request.form.get('for_delver'))

    return config_mod.list_of_versions(server_ip, service, config_ver, for_delver)


@bp.route('/versions/<service>/<server_ip>/<configver>', methods=['GET'])
@check_services
@get_user_params(disable=1)
@validate()
def show_config_version(service, server_ip: Union[IPvAnyAddress, DomainName], configver):
    server_ip = _authorized_config_server().ip
    roxywi_auth.page_for_admin(level=3)

    kwargs = {
        'serv': server_ip,
        'service': service,
        'lang': g.user_params['lang']
    }

    return render_template('configver.html', **kwargs)


@bp.route('/versions/<service>/<server_ip>/<configver>/save', methods=['POST'])
@check_services
@get_user_params()
@validate()
def save_version(service, server_ip: Union[IPvAnyAddress, DomainName], configver):
    server_ip = _authorized_config_server().ip
    roxywi_auth.page_for_admin(level=3)
    try:
        configver = config_common.resolve_saved_config_path(service, server_ip, configver)
    except ValueError as exc:
        return jsonify({'status': 'failed', 'error': safe_error_message(exc)}), 400
    service_desc = service_sql.select_service(service)
    save_action = request.json.get('action')
    try:
        deployment_policy.require_direct_deployment_for_server(
            server_ip, service, action=save_action
        )
    except RoxywiPermissionError as exc:
        return jsonify({'status': 'failed', 'error': exc.public_message}), 403
    try:
        roxywi_common.logging(
            server_ip, f"Version of config has been uploaded {configver}", login=1, keep_history=1, service=service
        )
    except Exception:
        pass

    if service == 'keepalived':
        stderr = config_mod.upload_and_restart(server_ip, configver, save_action, service)
    elif service in ('haproxy', 'nginx', 'apache'):
        config_file_name = config_sql.select_remote_path_from_version(server_ip=server_ip, service=service, local_path=configver)
        stderr = config_mod.master_slave_upload_and_restart(server_ip, configver, save_action, service_desc.slug, config_file_name=config_file_name)
    else:
        stderr = config_mod.master_slave_upload_and_restart(server_ip, configver, save_action, service)

    return DataStrResponse(data=stderr).model_dump(mode='json'), 201


@bp.route('/section/haproxy/<server_ip>')
@get_user_params()
@validate()
def haproxy_section(server_ip: Union[IPvAnyAddress, DomainName]):
    server = _authorized_config_server()
    server_ip = server.ip
    file_path = config_common.resolve_viewer_path('haproxy', request.args.get('file_path'))
    cfg = config_common.generate_config_path('haproxy', server_ip)
    try:
        error = config_mod.get_config(server_ip, cfg, config_file_name=file_path)
        sections = section_mod.get_sections(cfg)
    finally:
        Path(cfg).unlink(missing_ok=True)
    kwargs = {
        'is_restart': 0,
        'config': '',
        'serv': server_ip,
        'sections': sections,
        'file_path': file_path,
        'is_serv_protected': server_sql.is_serv_protected(server_ip),
        'error': error,
        'direct_deployment_allowed': deployment_policy.direct_deployment_allowed(
            server.group_id, 'haproxy'
        ),
        'lang': g.user_params['lang']
    }

    return render_template('sections.html', **kwargs)


@bp.route('/section/haproxy/<server_ip>/<section>')
@get_user_params()
@validate()
def haproxy_section_show(server_ip: Union[IPvAnyAddress, DomainName], section):
    server = _authorized_config_server()
    server_ip = server.ip
    try:
        file_path = config_common.resolve_viewer_path('haproxy', request.args.get('file_path'))
        section_line = request.args.get('section_line')
        section_line = int(section_line) if section_line is not None else None
    except ValueError as exc:
        return jsonify({'status': 'failed', 'error': safe_error_message(exc)}), 400
    cfg = config_common.generate_config_path('haproxy', server_ip)
    try:
        error = config_mod.get_config(server_ip, cfg, config_file_name=file_path)
        start_line, end_line, config_read = section_mod.get_section_from_config(cfg, section, section_line)
        sections = section_mod.get_sections(cfg)
        Path(cfg).replace(f'{cfg}.old')
    except ValueError as exc:
        return jsonify({'status': 'failed', 'error': safe_error_message(exc)}), 409
    finally:
        Path(cfg).unlink(missing_ok=True)
    server_id = server.server_id

    try:
        roxywi_common.logging(server_ip, f"A section {section} has been opened")
    except Exception:
        pass

    kwargs = {
        'is_restart': service_sql.select_service_setting(server_id, 'haproxy', 'restart'),
        'serv': server_ip,
        'sections': sections,
        'cfg': cfg,
        'config': config_read,
        'start_line': start_line,
        'end_line': end_line,
        'section': section,
        'file_path': file_path,
        'is_serv_protected': server_sql.is_serv_protected(server_ip),
        'error': error,
        'direct_deployment_allowed': deployment_policy.direct_deployment_allowed(
            server.group_id, 'haproxy'
        ),
        'lang': g.user_params['lang']
    }

    return render_template('sections.html', **kwargs)


@bp.route('/section/haproxy/<server_ip>/save', methods=['POST'])
@get_user_params()
@validate()
def haproxy_section_save(server_ip: Union[IPvAnyAddress, DomainName]):
    server_ip = _authorized_config_server().ip
    hap_configs_dir = config_common.get_config_dir('haproxy')
    cfg = config_common.generate_config_path('haproxy', server_ip)
    config_file = request.json.get('config')
    oldcfg = config_common.resolve_config_baseline('haproxy', server_ip, request.json.get('oldconfig'))
    try:
        file_path = config_common.resolve_viewer_path('haproxy', request.json.get('file_path'))
    except ValueError as exc:
        return jsonify({'status': 'failed', 'error': safe_error_message(exc)}), 400
    save = request.json.get('action')
    start_line = request.json.get('start_line')
    end_line = request.json.get('end_line')

    try:
        deployment_policy.require_direct_deployment_for_server(
            server_ip, 'haproxy', action=save
        )
    except RoxywiPermissionError as exc:
        return jsonify({'status': 'failed', 'error': exc.public_message}), 403

    if save == 'delete':
        config_file = ''
        save = 'reload'

    if '..' in config_file or '..' in oldcfg:
        return jsonify({'error': 'error: .. is not allowed'})

    config_file = section_mod.rewrite_section(start_line, end_line, oldcfg, config_file)

    try:
        with open(cfg, "w", encoding='utf-8', newline='') as conf:
            conf.write(config_file)
    except IOError as e:
        return f"error: Cannot read import config file: {safe_error_message(e)}"

    stderr = config_mod.master_slave_upload_and_restart(server_ip, cfg, save, 'haproxy', oldcfg=oldcfg, config_file_name=file_path)

    try:
        os.remove(f"{hap_configs_dir}*.old")
    except IOError:
        pass

    return DataStrResponse(data=stderr).model_dump(mode='json'), 201


@bp.route('/compare/<service>/<serv>')
@bp.route('/map/<service>/<serv>')
@get_user_params()
def show_compare_config(service, serv):
    kwargs = {
        'aftersave': '',
        'serv': serv,
        'cfg': '',
        'config': '',
        'config_file_name': '',
        'is_serv_protected': '',
        'is_restart': '',
        'service': service,
        'stderr': '',
        'error': '',
        'service_desc': service_sql.select_service(service),
        'lang': g.user_params['lang'],
        'user_subscription': roxywi_common.return_user_subscription(),
    }

    return render_template('config.html', **kwargs)


@bp.route('/compare/<service>/<server_ip>/files')
@check_services
def show_configs_for_compare(service, server_ip):
    return config_mod.show_compare_config(server_ip, service)


@bp.post('/compare/<service>/<server_ip>/show')
@check_services
def show_compare(service, server_ip):
    left = common.checkAjaxInput(request.json.get('left'))
    right = common.checkAjaxInput(request.json.get('right'))
    if '..' in left or '..' in right:
        return jsonify({'error': 'error: .. is not allowed'})
    try:
        compare = config_mod.compare_config(service, server_ip, left, right)
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(e, '')
    return jsonify({'compare': compare})


@bp.get('/map/<service>/<server_ip>/show')
@check_services
@get_user_params()
@validate()
def show_map(service: str, server_ip: Union[IPvAnyAddress, DomainName]):
    server_ip = str(server_ip)
    try:
        map_builders = {
            'haproxy': service_haproxy.show_map,
            'nginx': service_nginx.show_map,
        }
        if service not in map_builders:
            return jsonify({'error': 'Dependency map is not supported for this service'}), 405
        return jsonify(map_builders[service](server_ip, g.user_params['group_id']))
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(
            e, f'Cannot create {service.title()} dependency map'
        )
