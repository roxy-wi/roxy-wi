from contextlib import nullcontext
from typing import Union, Literal

from flask import g, request, jsonify
from flask.views import MethodView
from flask_pydantic import validate
from flask_jwt_extended import jwt_required
from peewee import SqliteDatabase

import app.modules.roxywi.common as roxywi_common
import app.modules.db.service as service_sql
import app.modules.db.service_command as service_command_sql
from app.modules.db.db_model import ServiceSetting
import app.modules.service.installation as service_mod
from app.modules.service import haproxy_install_mode
from app.modules.service.haproxy_releases import ReleaseSelectionError
from app.middleware import get_user_params, check_services, page_for_admin, check_group
from app.modules.common.common_classes import SupportClass
from app.modules.roxywi.class_models import ServiceInstall, IdStrResponse, BaseResponse, ServerInstall, HAClusterService
from app.views.service.views import ServiceView
from app.modules.roxywi.exception import RoxywiPermissionError
from app.modules.subscription.access import MANAGED_SERVICES, require_feature


def _additional_services_access_error(body: ServiceInstall):
    if not any((body.checker, body.metrics, body.auto_start)):
        return None
    try:
        require_feature(MANAGED_SERVICES)
    except RoxywiPermissionError as exc:
        return jsonify({'status': 'failed', 'error': exc.public_message}), 403
    return None


class InstallGetStatus(ServiceView):
    methods = ['GET']
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    def get(self, service: Literal['haproxy', 'nginx', 'apache', 'keepalived'], server_id: Union[int, str]):
        """
        This endpoint retrieves information about a specific service.
        ---
        tags:
          - Service Installation
        parameters:
          - in: path
            name: service
            type: 'string'
            required: true
            description: The type of service (haproxy, nginx, apache, keepalived)
          - in: path
            name: server_id
            type: 'integer'
            required: true
            description: The ID or IP of the server
        responses:
          200:
            description: Successful operation
            schema:
              type: 'object'
              properties:
                CurrConns:
                  type: 'string'
                  description: 'Current connections to HAProxy (only for HAProxy service)'
                Maxconn:
                  type: 'string'
                  description: 'Maximum connections to HAProxy (only for HAProxy service)'
                MaxconnReached:
                  type: 'string'
                  description: 'Max connections reached (only for HAProxy service)'
                Memmax_MB:
                  type: 'string'
                  description: 'Maximum memory in MB (only for HAProxy service)'
                PoolAlloc_MB:
                  type: 'string'
                  description: 'Memory pool allocated in MB (only for HAProxy service)'
                PoolUsed_MB:
                  type: 'string'
                  description: 'Memory pool used in MB (only for HAProxy service)'
                Uptime:
                  type: 'string'
                  description: 'Time the service has been active'
                Version:
                  type: 'string'
                  description: 'Version of the service'
                Process:
                  type: 'string'
                  description: 'Number of processes launched by the service'
                Status:
                  type: 'string'
                  description: 'Status of the service'
          default:
            description: Unexpected error
        """
        return super().get(service=service, server_id=server_id)


class InstallView(MethodView):
    methods = ['POST', 'PUT', 'DELETE']
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    @validate(body=ServiceInstall)
    def post(self, service: Literal['haproxy', 'nginx', 'apache', 'keepalived'], server_id: Union[int, str, None], body: ServiceInstall):
        """
        Install a specific service.
        ---
        tags:
          - Service Installation
        parameters:
          - in: path
            name: service
            type: 'integer'
            required: true
            description: The type of service (haproxy, nginx, apache, keepalived)
          - in: path
            name: server_id
            type: 'integer'
            required: true
            description: The ID or IP of the server
          - name body:
            in: body
            required: true
            schema:
              type: object
              properties:
                docker:
                  type: 'integer'
                  description: Should be service run in Docker container
                syn_flood:
                  type: 'integer'
                checker:
                  type: 'integer'
                metrics:
                  type: 'integer'
                auto_start:
                  type: 'integer'
        responses:
          201:
            description: Successful operation
          default:
            description: Unexpected error
        """
        access_error = _additional_services_access_error(body)
        if access_error is not None:
            return access_error

        try:
            if server_id is not None:
                server_id = SupportClass().return_server_ip_or_id(server_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')
        if not body.servers:
            body.servers = [ServerInstall(id=server_id)]
        if not body.services:
            body.services = {service: HAClusterService(enabled=1, docker=body.docker, container_engine=body.container_engine)}
        try:
            if body.auto_start:
                from app.modules.pacemaker.autostart import assert_unmanaged
                for node in body.servers:
                    for name,options in body.services.items():
                        if options.enabled:assert_unmanaged(node.id,name)
            task_id = service_mod.install_service(service, body)
        except haproxy_install_mode.HaproxyStatsModeError as exc:
            return jsonify(status='failed', code='stats_invalid_method', error=exc.public_message), 400
        except ReleaseSelectionError as exc:
            return jsonify({'status': 'failed', 'error': exc.public_message}), 400
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, f'Cannot install {service.title()}')

        if 'api' in request.url:
            try:
                service_sql.update_hapwi_server(server_id, body.checker, body.metrics, body.auto_start, service)
                service_command_sql.queue_checker_assignment(server_id, service, bool(body.checker))
                if service in {'haproxy', 'nginx', 'apache'}:
                    service_command_sql.queue_metrics_assignment(server_id, service, bool(body.metrics))
            except Exception as e:
                return roxywi_common.handler_exceptions_for_json_data(e, f'Cannot update Tools settings for {service.title()}')
        else:
            return jsonify({"status": "accepted", "tasks_ids": [task_id]}), 202
        return {'id': f'{server_id}-{service}', 'tasks_ids': [task_id]}, 201

    @validate(body=ServiceInstall)
    def put(self, service: Literal['haproxy', 'nginx', 'apache', 'keepalived'], server_id: Union[int, str, None], body: ServiceInstall):
        """
        Update service Tools settings.
        ---
        tags:
          - Service Installation
        parameters:
          - in: path
            name: service
            type: 'integer'
            required: true
            description: The type of service (haproxy, nginx, apache, keepalived)
          - in: path
            name: server_id
            type: 'integer'
            required: true
            description: The ID or IP of the server
          - name body:
            in: body
            required: true
            schema:
              type: object
              properties:
                docker:
                  type: 'integer'
                  description: Legacy Docker toggle (used when container_engine is omitted)
                container_engine:
                  type: 'string'
                  enum: [native, docker, podman]
                  description: Explicit HAProxy installation mode and container engine
                syn_flood:
                  type: 'integer'
                checker:
                  type: 'integer'
                metrics:
                  type: 'integer'
                auto_start:
                  type: 'integer'
        responses:
          201:
            description: Successful operation
          default:
            description: Unexpected error
        """
        access_error = _additional_services_access_error(body)
        if access_error is not None:
            return access_error

        try:
            server_id = SupportClass().return_server_ip_or_id(server_id)
            with haproxy_install_mode.guard(service, [server_id]):
                engine = service_mod.installation_engine(
                    {'docker': body.docker, 'container_engine': body.container_engine}
                ) if service == 'haproxy' else None
                transaction = nullcontext()
                if service == 'haproxy':
                    haproxy_install_mode.validate_switch(service, [server_id], engine)
                    database = ServiceSetting._meta.database
                    transaction_args = ('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ()
                    transaction = database.atomic(*transaction_args)
                if body.auto_start:
                    from app.modules.pacemaker.autostart import assert_unmanaged
                    assert_unmanaged(int(server_id), service)
                with transaction:
                    if service == 'haproxy':
                        values = haproxy_install_mode.binding_settings(
                            server_id, engine, can_change_identity=int(g.user_params['role']) <= 2)

                        for setting, value in values.items():
                            if not service_sql.insert_or_update_service_setting(server_id, service, setting, value):
                                raise RuntimeError('Cannot save HAProxy runtime binding')
                    service_sql.update_hapwi_server(server_id, body.checker, body.metrics, body.auto_start, service)
                    service_command_sql.queue_checker_assignment(server_id, service, bool(body.checker))
                    if service in {'haproxy', 'nginx', 'apache'}:
                        service_command_sql.queue_metrics_assignment(server_id, service, bool(body.metrics))
                    if service != 'haproxy':
                        service_sql.insert_or_update_service_setting(server_id, service, 'dockerized', int(body.docker))
        except haproxy_install_mode.HaproxyStatsModeError as exc:
            return jsonify(status='failed', code='stats_invalid_method', error=exc.public_message), 400
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, f'Cannot update Tools settings for {service.title()}')
        return IdStrResponse(id=f'{server_id}-{service}').model_dump(mode='json'), 201

    def delete(self, service: Literal['haproxy', 'nginx', 'apache', 'keepalived'], server_id: Union[int, str, None]):
        return BaseResponse().model_dump(mode='json'), 204
