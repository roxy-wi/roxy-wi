import json
import time
from typing import Union, Literal

from flask import abort, render_template, request, jsonify, g, Response, stream_with_context
from flask_jwt_extended import jwt_required
from flask_jwt_extended.exceptions import JWTExtendedException
from jwt.exceptions import InvalidTokenError
from werkzeug.exceptions import HTTPException
from flask_pydantic import validate
from pydantic import IPvAnyAddress

from app.routes.metric import bp
import app.modules.db.server as server_sql
import app.modules.db.metric as metric_sql
import app.modules.db.service as service_sql
import app.modules.db.service_event as service_event_sql
from app.middleware import check_services, get_user_params
import app.modules.common.common as common
import app.modules.roxywi.metrics as metric
import app.modules.roxywi.common as roxywi_common
from app.modules.roxywi import metric_access
from app.modules.roxywi.exception import RoxywiResourceNotFound
from app.modules.roxywi.class_models import DomainName, IpRequest
from app.modules.subscription.access import MANAGED_SERVICES, feature_required


@bp.before_request
@jwt_required()
@feature_required(MANAGED_SERVICES)
def before_request():
    """ Protect all the admin endpoints. """
    pass


def _active_metric_group():
    if not roxywi_common.check_user_group_for_flask():
        abort(403)
    return int(g.user_params['group_id'])


def _host_metric_target():
    group, _permissions = metric_access.principal()
    address = request.get_json()['ip']
    if not isinstance(address, str) or '%' in address:
        abort(400)
    # Local controller CPU/RAM remains available to authenticated group members.
    if address == '127.0.0.1':
        return address
    return metric_access.registered_server(address, group).ip


@bp.route('/<service>')
@check_services
@get_user_params()
def metrics(service):
    group_id = _active_metric_group()
    worker_state = service_event_sql.worker_summary(group_id=group_id).get('metrics', {})
    # Metrics workers may run on another host. Keep historical charts available
    # for registered workers even when collection has stopped.
    services = '1' if worker_state else '0'
    servers = metric_sql.select_metrics_enabled_with_group(service, group_id) if worker_state else []

    kwargs = {
        'servers': servers,
        'service': service,
        'services': services,
        'service_desc': service_sql.select_service(service),
        'user_subscription': roxywi_common.return_user_subscription(),
        'lang': g.user_params['lang']
    }

    return render_template('metrics.html', **kwargs)


@bp.post('/<service>/charts/snapshot')
@check_services
@get_user_params()
def chart_snapshot(service):
    group_id = _active_metric_group()
    minutes = request.form.get('time_range', type=int) if 'time_range' in request.form else 30
    if service not in ('haproxy', 'nginx', 'apache') or minutes not in (30, 60, 180, 360, 720):
        return jsonify(error='Invalid chart parameters'), 400

    if not service_event_sql.worker_summary(group_id=group_id).get('metrics'):
        return jsonify({})
    servers = metric_sql.select_metrics_enabled_with_group(service, group_id)
    return jsonify(metric.dashboard_snapshot(service, servers, minutes, request.form.get('http') == '1'))


@bp.route('/cpu', methods=['POST'])
@metric_access.guarded
@validate()
def metrics_cpu(body: IpRequest):
    return jsonify(metric.show_cpu_metrics(_host_metric_target()))


@bp.route('/ram', methods=['POST'])
@metric_access.guarded
@validate()
def metrics_ram(body: IpRequest):
    return jsonify(metric.show_ram_metrics(_host_metric_target()))


@bp.route('/<service>/table-metrics')
@check_services
def table_metrics(service):
    if not roxywi_common.check_user_group_for_flask():
        abort(403)
    lang = roxywi_common.get_user_lang_for_flask()
    group_id = roxywi_common.get_user_group(id=1)

    if service in ('nginx', 'apache'):
        table_stat = metric_sql.select_service_table_metrics(service, group_id)
    else:
        table_stat = metric_sql.select_table_metrics(group_id)

    return render_template('ajax/table_metrics.html', table_stat=table_stat, service=service, lang=lang)


@bp.post('/<service>/<server_ip>')
@metric_access.guarded
@validate()
def show_metric(service: str, server_ip: Union[IPvAnyAddress, DomainName]):
    group, permissions = metric_access.principal()
    server = metric_access.registered_server(metric_access.route_address(), group)
    if service not in ('haproxy', 'nginx', 'apache', 'waf'):
        abort(405, 'Wrong service')
    metric_access.service_access(service, server, permissions)
    server_ip = server.ip
    time_range = int(request.form.get('time_range', 30))

    if service in ('nginx', 'apache', 'waf'):
        return jsonify(metric.service_metrics(server_ip, server.hostname, service, time_range))
    elif service == 'haproxy':
        return jsonify(metric.haproxy_metrics(server_ip, server.hostname, time_range))

    return 'error: Wrong service'


@bp.post('/<service>/<server_ip>/http')
@metric_access.guarded
@validate()
def show_http_metric(service: Literal['haproxy'], server_ip: Union[IPvAnyAddress, DomainName]):
    group, permissions = metric_access.principal()
    server = metric_access.registered_server(metric_access.route_address(), group)
    metric_access.service_access(service, server, permissions)
    time_range = int(request.form.get('time_range', 30))

    return jsonify(metric.haproxy_http_metrics(server.ip, server.hostname, time_range))


@bp.route('/<service>/<server_ip>/<is_http>/chart-stream')
@metric_access.guarded
@validate()
def chart_data(service: str, server_ip: Union[IPvAnyAddress, DomainName], is_http: int):
    if service not in ('haproxy', 'nginx', 'apache', 'waf') or is_http not in (0, 1):
        abort(400, 'Invalid chart parameters')
    group_id, permissions = metric_access.principal()
    target = metric_access.registered_server(metric_access.route_address(), group_id)
    metric_access.service_access(service, target, permissions)
    server_ip = target.ip

    def sample():
        json_metric = {}
        if service in ('nginx', 'apache', 'waf'):
            chart_metrics = metric_sql.select_metrics(server_ip, service, time_range=1)
            for i in chart_metrics:
                json_metric['time'] = common.get_time_zoned_date(i['date'], '%H:%M:%S')
                json_metric['value'] = str(i['conn'])
        elif service == 'haproxy' and not is_http:
            chart_metrics = metric_sql.select_metrics(server_ip, 'haproxy', time_range=1)
            for i in chart_metrics:
                json_metric['time'] = common.get_time_zoned_date(i['date'], '%H:%M:%S')
                json_metric['value'] = str(i['curr_con'])
                json_metric['value1'] = str(i['cur_ssl_con'])
                json_metric['value2'] = str(i['sess_rate'])
        else:
            chart_metrics = metric_sql.select_metrics(server_ip, 'http_metrics', time_range=1)
            for i in chart_metrics:
                json_metric['time'] = common.get_time_zoned_date(i['date'], '%H:%M:%S')
                json_metric['value'] = str(i['ok_ans'])
                json_metric['value1'] = str(i['redir_ans'])
                json_metric['value2'] = str(i['not_found_ans'])
                json_metric['value3'] = str(i['err_ans'])
        return f"data:{json.dumps(json_metric)}\n\n"

    first_sample = sample()  # Fail before committing HTTP headers.

    def get_chart_data():
        yield first_sample
        while True:
            time.sleep(60)
            try:
                group, permissions = metric_access.principal(revalidate=True)
                # Revalidate the exact record and its stored address. Do not
                # resolve aliases or reload inventory on a live stream.
                node = server_sql.get_server(target.server_id)
                if group != group_id or int(node.group_id) != group or node.ip != server_ip:
                    return
                metric_access.service_access(service, node, permissions)
                data = sample()
            except (RoxywiResourceNotFound, JWTExtendedException, InvalidTokenError):
                return
            except HTTPException as exc:
                if exc.code in (401, 403, 404):
                    return
                metric_access.report_failure(exc)
                return
            except Exception as exc:
                metric_access.report_failure(exc)
                return
            yield data

    response = Response(stream_with_context(get_chart_data()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response
