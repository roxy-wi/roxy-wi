from functools import wraps

from flask.views import MethodView
from flask_pydantic import validate
from flask_pydantic.exceptions import ValidationError
from flask_jwt_extended import jwt_required
from flask import render_template, request, jsonify, g
from playhouse.shortcuts import model_to_dict

import app.modules.db.ha_cluster as ha_sql
import app.modules.db.service as service_sql
import app.modules.roxywi.common as roxywi_common
import app.modules.common.common as common
import app.modules.service.ha_cluster as ha_cluster
import app.modules.service.installation as service_mod
from app.middleware import get_user_params, page_for_admin, check_group, check_services
from app.modules.common.common_classes import SupportClass
from app.modules.roxywi.class_models import BaseResponse, IdResponse, HAClusterRequest, HAClusterVIP, GroupQuery
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiValidationError
from app.modules.service.haproxy_releases import ReleaseSelectionError


def _guard_requested_installation(function):
    @wraps(function)
    def wrapped(self, *args, body, **kwargs):
        if not body.reconfigure:
            return function(self, *args, body=body, **kwargs)
        try:
            with service_mod.cluster_installation_guard(body):
                return function(self, *args, body=body, **kwargs)
        except ReleaseSelectionError as error:
            return jsonify(status='failed', error=error.public_message), 400
    return wrapped


class HAMutationView(MethodView):
    def dispatch_request(self, *args, **kwargs):
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return super().dispatch_request(*args, **kwargs)
        from app.modules.service.ha_mutation import mutation
        body = request.get_json(silent=True) or {}
        servers = (body.get('servers') or []) if isinstance(body, dict) else []
        server_ids = []
        for server in servers if isinstance(servers, list) else []:
            try:
                server_ids.append(int(server['id']))
            except (KeyError, TypeError, ValueError):
                pass  # Body validation reports malformed member IDs below.
        try:
            with mutation(kwargs.get('cluster_id'), server_ids=server_ids, group_id=g.user_params['group_id']):
                return super().dispatch_request(*args, **kwargs)
        except RoxywiConflictError as error:
            return jsonify(error=error.public_message), 409
        except RoxywiValidationError as error:
            return jsonify(error=error.public_message), 400
        except ValidationError:
            # Preserve the application's field-level HTTP 400 validation response.
            raise
        except Exception as error:
            return roxywi_common.handler_exceptions_for_json_data(error, 'Cannot mutate cluster')


class HAView(HAMutationView):
    methods = ["GET", "POST", "PUT", "DELETE"]
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    def __init__(self):
        self.group_id = g.user_params['group_id']

    def get(self, service: str, cluster_id: int):
        """
        This endpoint retrieves information about the specified HA Cluster.
        ---
        tags:
          - HA Cluster
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to retrieve information from.'
            required: true
            type: 'integer'
        responses:
          200:
            description: HA details retrieved successfully
            schema:
              type: object
              properties:
                description:
                  type: string
                  description: Description of the HA
                eth:
                  type: string
                  description: Ethernet interface
                group_id:
                  type: integer
                  description: Group ID
                id:
                  type: integer
                  description: ID of the HA
                name:
                  type: string
                  description: Name of the listener
                pos:
                  type: integer
                  description: Position
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Assigned VRRP identifier for the default VIP, independent of the database router ID
                return_master:
                  type: integer
                  description: Return master flag
                servers:
                  type: array
                  items:
                    type: object
                    properties:
                      eth:
                        type: string
                        description: Ethernet interface
                      id:
                        type: integer
                        description: Server ID
                      master:
                        type: integer
                        description: Master flag
                services:
                  type: object
                  properties:
                    apache:
                      type: object
                      properties:
                        docker:
                          type: integer
                          description: Docker flag for Apache
                        enabled:
                          type: integer
                          description: Enabled flag for Apache
                    haproxy:
                      type: object
                      properties:
                        docker:
                          type: integer
                          description: Docker flag for HAProxy
                        enabled:
                          type: integer
                          description: Enabled flag for HAProxy
                    nginx:
                      type: object
                      properties:
                        docker:
                          type: integer
                          description: Docker flag for NGINX
                        enabled:
                          type: integer
                          description: Enabled flag for NGINX
                syn_flood:
                  type: integer
                  description: SYN Flood protection flag
                use_src:
                  type: integer
                  description: Use source flag
                vip:
                  type: string
                  description: Virtual IP address
                virt_server:
                  type: integer
                  description: Virtual server flag
        """
        if not cluster_id:
            if request.method == 'GET':
                kwargs = {
                    'is_needed_tool': common.is_tool('ansible'),
                    'user_subscription': roxywi_common.return_user_subscription(),
                    'lang': g.user_params['lang'],
                }

                return render_template('ha_cluster.html', **kwargs)
        else:
            settings = {}
            try:
                clusters = ha_sql.select_cluster(cluster_id)
                router_id = ha_sql.get_router_id(cluster_id, default_router=1)
                slaves = ha_sql.select_cluster_slaves(cluster_id, router_id)
                cluster_services = ha_sql.select_cluster_services(cluster_id)
                vip = ha_sql.select_cluster_vip(cluster_id, router_id)
                is_virt = ha_sql.check_ha_virt(vip.id)
            except Exception as e:
                return roxywi_common.handler_exceptions_for_json_data(e, '')
            if vip.use_src:
                use_src = 1
            else:
                use_src = 0

            for cluster in clusters:
                settings = model_to_dict(cluster)
            settings.setdefault('vip', vip.vip)
            settings['vrid'] = vip.router_id.vrid
            settings.setdefault('virt_server', is_virt)
            settings.setdefault('use_src', use_src)
            settings.setdefault('return_master', vip.return_master)
            settings['servers'] = []
            settings['services'] = {
                'haproxy': {
                    'enabled': 0,
                    'docker': 0
                },
                'nginx': {
                    'enabled': 0,
                    'docker': 0
                },
                'apache': {
                    'enabled': 0,
                    'docker': 0
                }
            }

            for slave in slaves:
                server_id = slave[0]
                if slave[31]:
                    settings.setdefault('eth', slave[32])
                server_settings = {'id': server_id, 'eth': slave[32], 'master': slave[31]}
                settings['servers'].append(server_settings)

            from app.modules.service import container_settings
            binding_id = next((node['id'] for node in settings['servers'] if node['master']),
                              settings['servers'][0]['id'] if settings['servers'] else None)
            for c_s in cluster_services:
                slug = {1: 'haproxy', 2: 'nginx', 4: 'apache'}.get(int(c_s.service_id))
                if not slug:
                    continue
                is_container = bool(binding_id and service_sql.select_service_setting(binding_id, slug, 'dockerized') == '1')
                engine = container_settings.runtime(binding_id, slug)['engine'] if is_container else 'native'
                settings['services'][slug] = {'enabled': 1, 'docker': int(is_container), 'container_engine': engine}

            return jsonify(settings)

    @validate(body=HAClusterRequest)
    @_guard_requested_installation
    def post(self, service: str, body: HAClusterRequest):
        """
        This endpoint allows to create a new HA cluster.
        ---
        tags:
          - HA Cluster
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: body
            name: body
            required: true
            schema:
              required:
                - name
                - services
              type: object
              properties:
                servers:
                  type: 'array'
                  description: Must be at least 2 servers. One of them must be master = 1
                  items:
                    type: 'object'
                    properties:
                      eth:
                        type: 'string'
                        description: Ethernet interface to bind VIP address
                      master:
                        type: 'integer'
                      id:
                        type: 'integer'
                name:
                  type: string
                description:
                  type: string
                vip:
                  type: string
                virt_server:
                  type: integer
                return_to_master:
                  type: string
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Optional VRID for the default VIP. Omit or use null for automatic allocation within the cluster.
                syn_flood:
                  type: integer
                use_src:
                  type: integer
                services:
                  type: object
                  additionalProperties:
                    type: object
                    properties:
                      enabled:
                        type: integer
                      docker:
                        type: integer
                router_id:
                  type: integer
        responses:
          201:
            description: HA cluster created successfully
          400:
            description: Invalid request data
          default:
            description: Unexpected error
        """
        if body.reconfigure:
            # The request guard owns the outer transaction. Exceptions must
            # escape it: converting an enqueue error to a response here would
            # commit a partially mutated cluster and its earlier jobs.
            cluster_id = ha_cluster.create_cluster(body, self.group_id)
            response, _ = self._install_service(body, cluster_id)
            return {'id': cluster_id, 'tasks_ids': response.get_json()['tasks_ids']}, 201

        try:
            cluster_id = ha_cluster.create_cluster(body, self.group_id)
        except (RoxywiConflictError, RoxywiValidationError):
            raise
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot create cluster')
        return {'id': cluster_id, 'tasks_ids': []}, 201

    @validate(body=HAClusterRequest)
    @_guard_requested_installation
    def put(self, service: str, cluster_id: int, body: HAClusterRequest):
        """
        This endpoint allows to update a HA cluster.
        ---
        tags:
          - HA Cluster
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to update'
            required: true
            type: 'integer'
          - in: body
            name: body
            required: true
            schema:
              required:
                - name
                - services
              type: object
              properties:
                servers:
                  type: 'array'
                  description: Must be at least 2 servers. One of them must be master = 1
                  items:
                    type: 'object'
                    properties:
                      eth:
                        type: 'string'
                        description: Ethernet interface to bind VIP address
                      master:
                        type: 'integer'
                      id:
                        type: 'integer'
                name:
                  type: string
                description:
                  type: string
                vip:
                  type: string
                virt_server:
                  type: integer
                return_to_master:
                  type: string
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Optional VRID for the default VIP. Omit or use null to retain the current value.
                syn_flood:
                  type: integer
                use_src:
                  type: integer
                services:
                  type: object
                  additionalProperties:
                    type: object
                    properties:
                      enabled:
                        type: integer
                      docker:
                        type: integer
        responses:
          201:
            description: HA cluster updated successfully
          400:
            description: Invalid request data
          404:
             description: HA cluster not found
          default:
            description: Unexpected error
        """
        if body.reconfigure:
            ha_cluster.update_cluster(body, cluster_id, self.group_id)
            return self._install_service(body, cluster_id)

        try:
            ha_cluster.update_cluster(body, cluster_id, self.group_id)
        except RoxywiConflictError:
            raise
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot update cluster')
        return BaseResponse().model_dump(mode='json'), 201

    @staticmethod
    def delete(service: str, cluster_id: int):
        """
        Delete a HA cluster
        ---
        tags:
          - HA Cluster
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to delete'
            required: true
            type: 'integer'
        responses:
          204:
            description: HA cluster deletion successful
          400:
            description: Invalid request data
          404:
             description: HA cluster not found
        """
        try:
            ha_cluster.delete_cluster(cluster_id)
            return BaseResponse().model_dump(mode='json'), 204
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot delete cluster')

    @staticmethod
    def _install_service(body: HAClusterRequest, cluster_id: int):
        with service_mod.cluster_installation_guard(body):
            tasks_ids = []
            try:
                task_id = service_mod.install_service('keepalived', body, cluster_id)
                tasks_ids.append(task_id)
            except Exception as e:
                raise e

            cluster_services = ha_cluster.get_services_dict(body)
            for service, value in cluster_services.items():
                if not value['enabled']:
                    continue
                else:
                    try:
                        task_id = service_mod.install_service(service, body)
                        tasks_ids.append(task_id)
                    except Exception as e:
                        raise e

            return jsonify({"status": "accepted", "tasks_ids": tasks_ids}), 202


class HAVIPView(HAMutationView):
    methods = ["GET", "POST", "PUT", "DELETE"]
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    def __init__(self):
        self.group_id = g.user_params['group_id']

    @staticmethod
    def get(service: str, cluster_id: int, vip_id: int):
        """
        This endpoint retrieves information about the specified VIP.
        ---
        tags:
          - HA Cluster VIP
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - name: cluster_id
            in: path
            type: integer
            required: true
            description: ID of the cluster
          - name: vip_id
            in: path
            type: integer
            required: true
            description: ID of the VIP
        responses:
          200:
            description: HAVIP details retrieved successfully
            schema:
              type: object
              properties:
                cluster_id:
                  type: integer
                  description: ID of the cluster
                eth:
                  type: string
                  description: Ethernet interface
                id:
                  type: integer
                  description: ID of the HAVIP
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Assigned VRRP identifier, independent of the database router ID
                return_master:
                  type: integer
                  description: Return master flag
                router_id:
                  type: integer
                  description: ID of the router
                servers:
                  type: array
                  items:
                    type: object
                    properties:
                      eth:
                        type: string
                        description: Ethernet interface
                      id:
                        type: integer
                        description: Server ID
                      master:
                        type: integer
                        description: Master flag
                use_src:
                  type: integer
                  description: Use source flag
                vip:
                  type: string
                  description: Virtual IP address
                virt_server:
                  type: integer
                  description: Virtual server flag
        """
        try:
            vip = ha_sql.select_cluster_vip_by_vip_id(cluster_id, vip_id)
            slaves = ha_sql.select_cluster_slaves(cluster_id, vip.router_id)
            settings = model_to_dict(vip, recurse=False)
            settings['vrid'] = vip.router_id.vrid
            is_virt = ha_sql.check_ha_virt(vip.id)
            settings.setdefault('virt_server', is_virt)
            settings['servers'] = []
            for slave in slaves:
                server_id = slave[0]
                if slave[31]:
                    settings.setdefault('eth', slave[32])
                server_settings = {'id': server_id, 'eth': slave[32], 'master': slave[31]}
                settings['servers'].append(server_settings)
            return jsonify(settings)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot get VIP')

    @validate(body=HAClusterVIP)
    def post(self, service: str, cluster_id: int, body: HAClusterVIP):
        """
        This endpoint allows to create a VIP for HA cluster.
        ---
        tags:
          - HA Cluster VIP
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to update'
            required: true
            type: 'integer'
          - in: body
            name: body
            required: true
            schema:
              required:
                - servers
                - vip
              type: object
              properties:
                servers:
                  type: 'array'
                  description: Must be at least 2 servers. One of them must be master = 1
                  items:
                    type: 'object'
                    properties:
                      id:
                        type: 'integer'
                      master:
                        type: 'integer'
                vip:
                  type: string
                virt_server:
                  type: integer
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Optional VRRP ID; omit or null for automatic selection on creation or to keep the value on edit
                return_master:
                  type: integer
                use_src:
                  type: integer
        responses:
          201:
            description: VIP created successfully
          400:
            description: Invalid request data
          404:
             description: VIP not found
          default:
            description: Unexpected error
        """
        try:
            vip_id = ha_cluster.insert_vip(cluster_id, body, self.group_id)
            return IdResponse(id=vip_id).model_dump(mode='json'), 201
        except RoxywiConflictError:
            raise
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot create VIP')

    @validate(body=HAClusterVIP)
    def put(self, service: str, cluster_id: int, vip_id: int, body: HAClusterVIP):
        """
        This endpoint allows to update a VIP for HA cluster.
        ---
        tags:
          - HA Cluster VIP
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to update'
            required: true
            type: 'integer'
          - in: 'path'
            name: 'vip_id'
            description: 'ID of the VIP to update'
            required: true
            type: 'integer'
          - in: body
            name: body
            required: true
            schema:
              required:
                - servers
                - vip
              type: object
              properties:
                servers:
                  type: 'array'
                  description: Must be at least 2 servers. One of them must be master = 1
                  items:
                    type: 'object'
                    properties:
                      id:
                        type: 'integer'
                      master:
                        type: 'integer'
                vip:
                  type: string
                virt_server:
                  type: integer
                vrid:
                  type: integer
                  minimum: 1
                  maximum: 255
                  description: Optional VRRP ID; omit or null for automatic selection on creation or to keep the value on edit
                return_master:
                  type: string
                use_src:
                  type: integer
        responses:
          201:
            description: VIP updated successfully
          400:
            description: Invalid request data
          404:
             description: VIP not found
          default:
            description: Unexpected error
        """
        try:
            vip = ha_sql.select_cluster_vip_by_vip_id(cluster_id, vip_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot find VIP')
        try:
            ha_cluster.update_vip(cluster_id, vip.router_id, body, self.group_id)
            return BaseResponse().model_dump(mode='json'), 201
        except RoxywiConflictError:
            raise
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot update VIP')

    @staticmethod
    def delete(service: str, cluster_id: int, vip_id: int):
        """
        Delete a VIP
        ---
        tags:
          - HA Cluster VIP
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to delete VIP from'
            required: true
            type: 'integer'
          - in: 'path'
            name: 'vip_id'
            description: 'ID of the VIP to delete'
            required: true
            type: 'integer'
        responses:
          204:
            description: VIP deletion successful
          400:
            description: Invalid request data
          404:
             description: VIP not found
        """
        try:
            ha_cluster.delete_vip(cluster_id, vip_id)
            return BaseResponse().model_dump(mode='json'), 204
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot delete VIP')


class HAVIPsView(MethodView):
    methods = ["GET"]
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    @staticmethod
    def get(service: str, cluster_id: int):
        """
        This endpoint retrieves information about the specified VIPs.
        ---
        tags:
          - HA Cluster VIP
        parameters:
          - in: 'path'
            name: 'service'
            description: 'Can be only "cluster"'
            required: true
            type: 'string'
          - in: 'path'
            name: 'cluster_id'
            description: 'ID of the HA cluster to retrieve'
            required: true
            type: 'integer'
        responses:
          200:
            description: Successful operation
            schema:
              type: 'array'
              items:
                type: 'object'
                properties:
                  cluster_id:
                    type: 'object'
                    properties:
                      description:
                        type: 'string'
                      group_id:
                        type: 'integer'
                      id:
                        type: 'integer'
                      name:
                        type: 'string'
                      pos:
                        type: 'integer'
                      syn_flood:
                        type: 'integer'
                  id:
                    type: 'integer'
                  vrid:
                    type: integer
                    minimum: 1
                    maximum: 255
                    description: Assigned VRRP identifier, independent of the database router ID
                  return_master:
                    type: 'integer'
                  router_id:
                    type: 'integer'
                  use_src:
                    type: 'integer'
                  vip:
                    type: 'string'
          default:
            description: Unexpected error
        """
        vips = ha_sql.select_cluster_vips(cluster_id)
        vips = [dict(model_to_dict(vip, recurse=False), vrid=vip.router_id.vrid) for vip in vips]
        return jsonify(vips)


class HAClustersView(MethodView):
    methods = ["GET"]
    decorators = [jwt_required(), get_user_params(), check_services, page_for_admin(level=3), check_group()]

    @validate(query=GroupQuery)
    def get(self, service: str, query: GroupQuery):
        """
        Get HA clusters list.

        ---
        tags:
          - HA Clusters
        summary: Retrieve a list of clusters based on a specific group ID.
        description: Returns a list of clusters for a given group ID. The response contains information about clusters such as `description`, `group_id`, `id`, `name`, `pos`, and other attributes.
        parameters:
          - name: service
            in: path
            type: string
            required: true
            description: The service identifier. Can be only "cluster".
          - name: group_id
            in: query
            required: false
            type: integer
            description: The ID of the group used to filter clusters. Only for superAdmin role.
        responses:
          200:
            description: A list of clusters.
            schema:
              type: array
              items:
                type: object
                properties:
                  description:
                    type: string
                    description: Description of the cluster.
                  group_id:
                    type: integer
                    description: ID of the group the cluster belongs to.
                  id:
                    type: integer
                    description: Cluster ID.
                  name:
                    type: string
                    description: Name of the cluster.
                  pos:
                    type: integer
                    description: Position of the cluster.
                  syn_flood:
                    type: integer
                    description: SYN flood state of the cluster.
        """
        clusters_list = []
        group_id = SupportClass.return_group_id(query)
        clusters = ha_sql.select_clusters(group_id)
        for cluster in clusters:
            clusters_list.append(model_to_dict(cluster, recurse=False))

        return jsonify(clusters_list)
