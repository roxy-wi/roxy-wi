from flask.views import MethodView
from flask_pydantic import validate
from flask import jsonify
from playhouse.shortcuts import model_to_dict
from flask_jwt_extended import jwt_required

import app.modules.db.backup as backup_sql
import app.modules.db.server as server_sql
import app.modules.db.service as service_sql
import app.modules.service.backup as backup_mod
import app.modules.roxywi.common as roxywi_common
from app.middleware import get_user_params, page_for_admin, check_group
from app.modules.subscription.access import GIT_BACKUP, feature_required
from app.modules.roxywi.class_models import BackupRequest, S3BackupRequest, GitBackupRequest, BaseResponse
from app.modules.common.common_classes import SupportClass


def _require_server_access(server_id: int) -> None:
    SupportClass().return_server_ip_or_id(int(server_id))


def _get_authorized_backup(backup_id: int, backup_type: str):
    backup = backup_sql.get_backup(backup_id, backup_type)
    _require_server_access(backup.server_id_id if backup_type == 'git' else backup.server_id)
    return backup


class BackupView(MethodView):
    methods = ['GET', 'POST', 'PUT', 'DELETE']
    decorators = [jwt_required(), get_user_params(), page_for_admin(), check_group()]

    def __init__(self, is_api=True):
        self.is_api = is_api

    @staticmethod
    def get(backup_id: int):
        """
        Retrieves the details of a specific backup configuration.
        ---
        tags:
          - File system backup
        parameters:
          - in: path
            name: backup_id
            type: integer
            required: true
            description: The ID of the specific backup
        responses:
          200:
            description: Successful operation
            schema:
              type: 'object'
              properties:
                cred_id:
                    type: 'integer'
                    description: 'Credentials ID for the backup task'
                description:
                    type: 'string'
                    description: 'Description for the backup configuration'
                id:
                    type: 'integer'
                    description: 'Unique identifier of the backup configuration'
                rhost:
                    type: 'string'
                    description: 'The remote server where backup files should be stored'
                rpath:
                    type: 'string'
                    description: 'The path on the remote server where backup files should be stored'
                server:
                    type: 'string'
                    description: 'The server to be backed up'
                time:
                    type: 'string'
                    description: 'The timing for the backup task'
                type:
                    type: 'string'
                    description: 'Type of the operation'
          default:
            description: Unexpected error
        """
        try:
            backup = _get_authorized_backup(backup_id, 'fs')
            backup.server_id = int(backup.server_id)
            backup.description = str(backup.description).replace("'", "")
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')

        from app.modules.service.backup_scheduler import schedule_state
        return jsonify({**model_to_dict(backup), 'schedule': schedule_state('fs', backup_id)})

    @validate(body=BackupRequest)
    def post(self, body: BackupRequest):
        """
        Create a new file system backup for services.
        ---
        tags:
          - File system backup
        parameters:
          - name: config
            in: body
            required: true
            description: The configuration for backup service
            schema:
              type: 'object'
              required:
                - cred_id
                - rhost
                - rpath
                - server_id
                - rserver
                - time
                - type
              properties:
                server_id:
                    type: 'string'
                    description: 'The server ID to be backed up'
                rserver:
                    type: 'string'
                    description: 'The remote server where backup files should be stored'
                    example: 10.0.0.1
                rpath:
                    type: 'string'
                    description: 'The path on the remote server where backup files should be stored'
                    example: /var/backup/
                type:
                    type: 'string'
                    description: 'Type of the operation'
                    enum: [backup, synchronization]
                time:
                    type: 'string'
                    description: 'The timing for the backup task'
                    enum: [hourly, daily, weekly, monthly]
                cred_id:
                    type: 'string'
                    description: 'Credentials ID for the backup task'
                description:
                    type: 'string'
                    description: 'Description for the backup configuration'
        responses:
          201:
            description: Successful operation
          default:
            description: Unexpected error
        """
        try:
            _require_server_access(body.server_id)
            return backup_mod.create_backup(body, self.is_api)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')

    @validate(body=BackupRequest)
    def put(self, backup_id: int, body: BackupRequest):
        """
        Update the file system backup for services.
        ---
        tags:
          - File system backup
        parameters:
          - in: 'path'
            name: 'backup_id'
            description: 'ID of the backup to be updated'
            required: true
            type: 'integer'
          - name: config
            in: body
            required: true
            description: The configuration for backup service
            schema:
              type: 'object'
              required:
                - cred_id
                - rhost
                - rpath
                - server_id
                - rserver
                - time
                - type
              properties:
                server_id:
                    type: 'integer'
                    description: 'The server ID to be backed up'
                rserver:
                    type: 'string'
                    description: 'The remote server where backup files should be stored'
                    example: 10.0.0.1
                rpath:
                    type: 'string'
                    description: 'The path on the remote server where backup files should be stored'
                    example: /var/backup/
                type:
                    type: 'string'
                    description: 'Type of the operation'
                    enum: [backup, synchronization]
                time:
                    type: 'string'
                    description: 'The timing for the backup task'
                    enum: [hourly, daily, weekly, monthly]
                cred_id:
                    type: 'string'
                    description: 'Credentials ID for the backup task'
                description:
                    type: 'string'
                    description: 'Description for the backup configuration'
        responses:
          201:
            description: Successful operation
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 'fs')
            _require_server_access(body.server_id)
            return backup_mod.update_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')

    @validate(body=BackupRequest)
    def delete(self, backup_id: int, body: BackupRequest):
        """
        Delete the file system backup for services.
        ---
        tags:
          - File system backup
        parameters:
          - in: 'path'
            name: 'backup_id'
            description: 'ID of the backup to be deleted'
            required: true
            type: 'integer'
          - name: config
            in: body
            required: true
            description: The configuration for backup service
            schema:
              type: 'object'
              properties:
                server_id:
                    type: 'integer'
                    description: 'The server ID to be backed up'
                cred_id:
                    type: 'string'
                    description: 'Credentials ID for the backup task'
        responses:
          204:
            description: Successful operation
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 'fs')
            _require_server_access(body.server_id)
            return backup_mod.delete_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')


class S3BackupView(MethodView):
    methods = ['GET', 'POST', 'PUT', 'DELETE']
    decorators = [jwt_required(), get_user_params(), page_for_admin(), check_group()]

    def __init__(self, is_api=True):
        self.is_api = is_api

    @staticmethod
    def get(backup_id: int):
        """
        Retrieves the details of a specific S3 backup configuration.
        ---
        tags:
          - S3 Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the specific S3 backup
        responses:
          200:
            description: Successful operation
            schema:
              type: 'object'
              properties:
                access_key:
                    type: 'string'
                    description: 'The access key for S3'
                bucket:
                    type: 'string'
                    description: 'The S3 bucket where the backup is stored'
                description:
                    type: 'string'
                    description: 'Description for the S3 backup configuration'
                id:
                    type: 'integer'
                    description: 'Unique identifier of the S3 backup configuration'
                s3_server:
                    type: 'string'
                    description: 'The S3 server where the backup is stored'
                secret_key:
                    type: 'string'
                    description: 'The secret key for S3 access'
                server_id:
                    type: 'integer'
                    description: 'The server ID that was backed up'
                time:
                    type: 'string'
                    description: 'The timing for the S3 backup task'
          default:
            description: Unexpected error
        """
        try:
            backup = _get_authorized_backup(backup_id, 's3')
            backup.server_id = int(backup.server_id)
            backup.description = str(backup.description).replace("'", "")
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')

        from app.modules.service.backup_scheduler import schedule_state
        return jsonify({**model_to_dict(backup), 'schedule': schedule_state('s3', backup_id)})

    @validate(body=S3BackupRequest)
    def post(self, body: S3BackupRequest):
        """
        Schedule an S3 backup
        For DNS names include the HTTP or HTTPS scheme. Bare IP addresses use
        HTTPS. Use a bracketed IPv6 URL for a custom port. Supply the bucket
        and credentials separately.
        ---
        tags:
          - S3 Backup
        parameters:
          - name: config
            in: body
            required: true
            description: The configuration for S3 backup service
            schema:
              type: 'object'
              required:
                - s3_server
                - server_id
                - bucket
                - secret_key
                - access_key
                - time
              properties:
                s3_server:
                    type: 'string'
                    description: 'S3 origin without a path, query string, fragment or credentials'
                    example: 'https://[2001:db8::1]:9443'
                server_id:
                    type: 'integer'
                    description: 'The server ID to be backed up'
                bucket:
                    type: 'string'
                    description: 'The S3 bucket where the backup should be stored'
                secret_key:
                    type: 'string'
                    description: 'The secret key for S3 access'
                access_key:
                    type: 'string'
                    description: 'The access key for S3'
                time:
                    type: 'string'
                    description: 'The timing for the S3 backup task'
                    enum: [hourly, daily, weekly, monthly]
                description:
                    type: 'string'
                    description: 'Description for the S3 backup configuration'
        responses:
          202:
            description: Schedule saved. The response includes the backup id and receipt in tasks_ids. The transfer runs later.
          409:
            description: The server already has an S3 backup schedule.
          default:
            description: Unexpected error
        """
        try:
            _require_server_access(body.server_id)
            return backup_mod.create_s3_backup(body, self.is_api)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot create S3 backup')

    @validate(body=S3BackupRequest)
    def put(self, backup_id: int, body: S3BackupRequest):
        """
        Update an S3 backup schedule
        ---
        tags:
          - S3 Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the specific S3 backup
          - name: config
            in: body
            required: true
            description: The configuration for S3 backup service
            schema:
              type: 'object'
              required:
                - s3_server
                - server_id
                - bucket
                - secret_key
                - access_key
                - time
              properties:
                s3_server:
                    type: 'string'
                    description: 'S3 HTTP(S) origin or bare IP address. Include the scheme for DNS names.'
                    example: 'https://s3.example.com'
                server_id:
                    type: 'integer'
                    description: 'The server ID to be backed up'
                bucket:
                    type: 'string'
                    description: 'The S3 bucket where the backup should be stored'
                secret_key:
                    type: 'string'
                    description: 'The secret key for S3 access'
                access_key:
                    type: 'string'
                    description: 'The access key for S3'
                time:
                    type: 'string'
                    description: 'The timing for the S3 backup task'
                    enum: [hourly, daily, weekly, monthly]
                description:
                    type: 'string'
                    description: 'Description for the S3 backup configuration'
        responses:
          202:
            description: Schedule updated. The receipt in tasks_ids records the configuration change.
          409:
            description: The schedule cannot be edited or the target server already has an S3 schedule.
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 's3')
            _require_server_access(body.server_id)
            return backup_mod.update_s3_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot update S3 backup')

    @validate(body=S3BackupRequest)
    def delete(self, backup_id: int, body: S3BackupRequest):
        """
        Deletes a specific S3 based backup configuration.
        ---
        tags:
          - S3 Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the specific S3 backup
          - in: body
            name: s3_details
            required: true
            description: The details of the S3 backup to be deleted
            schema:
              type: 'object'
              required: [server_id, bucket]
              properties:
                bucket:
                    type: 'string'
                    description: 'The S3 bucket where the backup is stored'
                server_id:
                    type: 'integer'
                    description: 'The server ID that was backed up'
        responses:
          202:
            description: Schedule deleted. Objects in the bucket are retained.
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 's3')
            _require_server_access(body.server_id)
            return backup_mod.delete_s3_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot delete S3 backup')


class GitBackupView(MethodView):
    methods = ['GET', 'POST', 'PUT', 'DELETE']
    decorators = [jwt_required(), get_user_params(), page_for_admin(), check_group()]

    def __init__(self, is_api=True):
        self.is_api = is_api

    @staticmethod
    @feature_required(GIT_BACKUP)
    def get(backup_id: int):
        """
        Retrieves the details of a specific Git backup configuration.
        ---
        tags:
          - Git Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the specific Git backup
        responses:
          200:
            description: Successful operation
            schema:
              type: 'object'
              properties:
                branch:
                    type: 'string'
                    description: 'The branch the backup is on'
                cred_id:
                    type: 'integer'
                    description: 'The ID of the credentials used for the backup'
                description:
                    type: 'string'
                    description: 'Description for the Git backup configuration'
                id:
                    type: 'integer'
                    description: 'The ID of the backup'
                time:
                    type: 'string'
                    description: 'The timing for the Git backup task'
                repo:
                    type: 'string'
                    description: 'The repository URL for the backup'
                server_id:
                    type: 'integer'
                    description: 'The ID of the server that was backed up'
                service_id:
                    type: 'integer'
                    description: 'The service ID of the backup'
          default:
            description: Unexpected error
        """
        try:
            backup = _get_authorized_backup(backup_id, 'git')
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, '')

        return jsonify(model_to_dict(backup, recurse=False))

    @feature_required(GIT_BACKUP)
    @validate(body=GitBackupRequest)
    def post(self, body: GitBackupRequest):
        """
        Schedule Git backups on a managed server
        Set init to true only for a new repository. For an existing checkout,
        verify the origin remote and local branch before scheduling the job.
        ---
        tags:
          - Git Backup
        parameters:
          - name: config
            in: body
            required: true
            description: The configuration for Git backup service
            schema:
              type: 'object'
              required:
                - cred_id
                - server_id
                - service_id
                - branch
                - time
              properties:
                server_id:
                    type: 'integer'
                    description: 'Managed server ID'
                service_id:
                    type: 'integer'
                    description: 'Service ID: 1: HAProxy, 2: NGINX, 3: Keepalived, 4: Apache'
                    example: 1
                init:
                    type: 'boolean'
                    default: false
                    description: 'Initialize a new repository and configure origin'
                repo:
                    type: 'string'
                    description: 'Destination URL required when init is true'
                    example: git@github.com:Example/haproxy_configs
                branch:
                    type: 'string'
                    description: 'Local branch to push to origin'
                    example: 'main'
                time:
                    type: 'string'
                    description: 'The timing for the Git backup task'
                    enum: [hourly, daily, weekly, monthly, yearly, annually, reboot]
                cred_id:
                    type: 'integer'
                    description: 'The ID of the credentials to be used for backup'
                description:
                    type: 'string'
                    description: 'Description for the Git backup configuration'
        responses:
          202:
            description: Returns the Git job id and the setup operation IDs in tasks_ids. Verify the scheduled push separately.
          default:
            description: Unexpected error
        """
        try:
            _require_server_access(body.server_id)
            return backup_mod.create_git_backup(body, self.is_api)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot create GIT backup')

    @feature_required(GIT_BACKUP)
    @validate(body=GitBackupRequest)
    def put(self, backup_id: int, body: GitBackupRequest):
        """
        Reapply a Git backup schedule
        Read the existing job with GET, omit id from the body and set init
        to false to reuse the checkout. Preserve the server and service IDs.
        Updating the schedule does not push pending commits.
        ---
        tags:
          - Git Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the existing Git backup job
          - name: config
            in: body
            required: true
            description: The configuration for Git backup service
            schema:
              type: 'object'
              required:
                - cred_id
                - server_id
                - service_id
                - branch
                - time
              properties:
                server_id:
                    type: 'integer'
                    description: 'Managed server ID'
                service_id:
                    type: 'integer'
                    description: 'Service ID: 1: HAProxy, 2: NGINX, 3: Keepalived, 4: Apache'
                    example: 1
                init:
                    type: 'boolean'
                    default: false
                    description: 'Leave false to preserve the existing checkout'
                repo:
                    type: 'string'
                    description: 'Keep the saved repository URL. With init false the job uses the existing origin.'
                    example: git@github.com:Example/haproxy_configs
                branch:
                    type: 'string'
                    description: 'Local branch to push to origin'
                    example: 'main'
                time:
                    type: 'string'
                    description: 'The timing for the Git backup task'
                    enum: [hourly, daily, weekly, monthly, yearly, annually, reboot]
                cred_id:
                    type: 'integer'
                    description: 'The ID of the credentials to be used for backup'
                description:
                    type: 'string'
                    description: 'Description for the Git backup configuration'
        responses:
          202:
            description: Queued the cron update. Check the operations in tasks_ids before verifying the next push.
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 'git')
            _require_server_access(body.server_id)
            return backup_mod.update_git_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot update GIT backup')

    @feature_required(GIT_BACKUP)
    @validate(body=GitBackupRequest)
    def delete(self, backup_id: int, body: GitBackupRequest):
        """
        Deletes a specific Git based backup configuration.
        ---
        tags:
          - Git Backup
        parameters:
          - in: path
            name: backup_id
            type: 'integer'
            required: true
            description: The ID of the specific Git backup
          - name: config
            in: body
            required: true
            description: The configuration for Git backup service delete operation
            schema:
              type: 'object'
              required: [server_id, service_id, cred_id]
              properties:
                cred_id:
                    type: 'integer'
                    description: 'SSH credential ID configured for this job'
                server_id:
                    type: 'integer'
                    description: 'ID of the server from where the backup is to be deleted'
                service_id:
                    type: 'integer'
                    description: 'Service ID of the backup to be deleted'
        responses:
          202:
            description: Queued removal of the cron entry. Check the operations in tasks_ids.
          default:
            description: Unexpected error
        """
        try:
            _get_authorized_backup(backup_id, 'git')
            _require_server_access(body.server_id)
            return backup_mod.delete_git_backup(body, backup_id)
        except Exception as e:
            return roxywi_common.handler_exceptions_for_json_data(e, 'Cannot delete GIT backup')
