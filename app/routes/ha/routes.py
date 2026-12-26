from flask import abort, render_template, g, jsonify, request
from flask_jwt_extended import jwt_required
from playhouse.shortcuts import model_to_dict

from app.routes.ha import bp
from app.modules.db.db_model import HaCluster
from app.middleware import get_user_params, check_services
import app.modules.db.ha_cluster as ha_sql
import app.modules.roxywi.common as roxywi_common
from app.views.ha.views import HAView

bp.add_url_rule('/<service>', view_func=HAView.as_view('ha_cluster'), methods=['GET'], defaults={'cluster_id': None})


@bp.before_request
@jwt_required()
@get_user_params()
def before_request():
    """ Protect all the admin endpoints. """
    if request.method!='GET' and (request.view_args or {}).get('cluster_id') and '/api/readiness/' not in request.path and '/api/maintenance/' not in request.path:
        from app.modules.service.ha_maintenance import assert_idle
        from app.modules.roxywi.exception import RoxywiConflictError
        try:assert_idle('keepalived',request.view_args['cluster_id'],g.user_params['group_id'])
        except RoxywiConflictError as error:return jsonify(error=error.public_message),409


@bp.route('/<service>/get/<int:cluster_id>')
@check_services
@get_user_params()
def get_ha_cluster(service, cluster_id):
    from app.routes.ha.dashboard import cluster_card

    cluster = HaCluster.get_or_none((HaCluster.id == cluster_id) & (HaCluster.group_id == g.user_params['group_id']))
    if cluster is None:
        return jsonify(error='Cluster not found in the active group'), 404
    return render_template('ajax/ha/clusters.html', cards=[cluster_card(cluster, 'keepalived')], lang=g.user_params['lang'])


@bp.route('/<service>/<int:cluster_id>')
@check_services
@get_user_params()
def show_ha_cluster(service, cluster_id):
    from app.routes.service.routes import render_service_page

    cluster = HaCluster.get_or_none(
        (HaCluster.id == cluster_id) & (HaCluster.group_id == g.user_params['group_id'])
    )
    if cluster is None:
        abort(404)
    return render_service_page('keepalived', None, ha_cluster=cluster)


@bp.route('/<service>/slaves/<int:cluster_id>', defaults={'vip_id': False}, methods=['GET'])
@bp.route('/<service>/slaves/<int:cluster_id>/<int:vip_id>', methods=['GET'])
@check_services
@get_user_params()
def get_slaves(service, cluster_id, vip_id):
    lang = g.user_params['lang']
    if not vip_id:
        router_id = ha_sql.get_router_id(cluster_id, default_router=1)
    else:
        vip = ha_sql.select_cluster_vip_by_vip_id(cluster_id, vip_id)
        router_id = vip.router_id
    slaves = ha_sql.select_cluster_slaves(cluster_id, router_id)

    return render_template('ajax/ha/add_vip_slaves.html', lang=lang, slaves=slaves)


@bp.route('/<service>/slaves/servers/<int:cluster_id>')
@check_services
@get_user_params()
def get_server_slaves(service, cluster_id):
    group_id = g.user_params['group_id']
    lang = g.user_params['lang']
    try:
        router_id = ha_sql.get_router_id(cluster_id, default_router=1)
        slaves = ha_sql.select_cluster_slaves(cluster_id, router_id)
    except Exception:
        slaves = ''
    free_servers = ha_sql.select_ha_cluster_not_masters_not_slaves(group_id)

    return render_template('ajax/ha/slave_servers.html', free_servers=free_servers, slaves=slaves, lang=lang)


@bp.route('/<service>/masters')
@check_services
@get_user_params()
def get_masters(service):
    group_id = g.user_params['group_id']
    try:
        free_servers = ha_sql.select_ha_cluster_not_masters_not_slaves(group_id)
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot get free servers')

    return jsonify([model_to_dict(free) for free in free_servers])


@bp.route('/<service>/<int:cluster_id>/status')
@check_services
@get_user_params()
def check_cluster_status(service: str, cluster_id: int):
    from app.modules.service.keepalived import cluster_status
    from app.modules.service.ha_access import allowed_providers

    if 'keepalived' not in allowed_providers(g.user_params['user_services']):
        return jsonify(error='Keepalived access is required'), 403
    try:
        result = cluster_status(cluster_id, g.user_params['group_id'])
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot check cluster')
    return jsonify(result)
