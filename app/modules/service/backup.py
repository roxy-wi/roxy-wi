from flask import g, render_template

import app.modules.db.sql as sql
import app.modules.db.backup as backup_sql
import app.modules.db.server as server_sql
import app.modules.db.service as service_sql
import app.modules.server.ssh as ssh_mod
import app.modules.roxywi.common as roxywi_common
import app.modules.service.installation as installation_mod
from app.modules.db.db_model import InstallationTasks
from app.modules.subscription.access import GIT_BACKUP, is_feature_available, require_feature
from app.modules.roxywi.class_models import (
    BackupRequest, EscapedString, GitBackupRequest, IdDataResponse, IdResponse, S3BackupRequest,
)
from app.modules.roxywi.exception import RoxywiConflictError
from app.modules.service import backup_scheduler, profile_lifecycle


def backup_form_options(group_id: int) -> dict:
    """Use the active group's servers and SSH keys for both the list and the dialogs."""
    servers = roxywi_common.get_dick_permit(virt=1, disable=0, only_group=1)
    subscription = roxywi_common.return_user_subscription()
    return {
        'git_available': is_feature_available(GIT_BACKUP, subscription),
        # Creation uses /server/backup. PUT and DELETE go through the API plan check.
        'api_available': subscription['user_status'] != 0 and subscription['user_plan'] != 'user',
        'servers': {row[0]: EscapedString.display_value(row[1]) for row in servers},
        'display_value': EscapedString.display_value,
        'credentials': {
            row['id']: row['name'] for row in ssh_mod.admin_credentials(group_id) if row['key_enabled']
        },
        'services': {
            row.service_id: row.service for row in service_sql.select_services() if row.service_id in (1, 2, 3, 4)
        },
    }


def _render_backup_row(kind: str, backup_id: int) -> str:
    job = backup_sql.get_backup(backup_id, kind)
    if kind != 'git':
        job.schedule_state = backup_scheduler.schedule_state(kind, backup_id)
    return render_template(
        'ajax/new_backup.html', kind=kind, jobs=[job], can_manage=True,
        lang=g.user_params['lang'], **backup_form_options(g.user_params['group_id']),
    )


def _schedule_receipt(kind, server_id, action):
    """Keep the existing 202/tasks_ids contract for synchronous schedule changes."""
    from app.modules.common.time import utc_now
    claims = roxywi_common.get_jwt_token_claims()
    return InstallationTasks.insert(
        service_name=f'{"S3" if kind == "s3" else "Filesystem"} backup schedule {action}',
        server_ids=[server_id], user_id=claims.get('user_id'), group_id=claims.get('group'),
        operation_type='backup', status='completed',
        start_date=utc_now(), finish_date=utc_now(), updated_at=utc_now(),
    ).execute()


def _validate_config(kind, data):
    from pathlib import PurePosixPath
    from app.modules.service.backup_transfer import endpoint_url
    backup_scheduler.next_run(data.time, backup_scheduler.schedule_timezone(), backup_scheduler.utc_now())
    server = server_sql.get_server(data.server_id)
    if kind == 'fs':
        if not data.rserver or not data.rpath or data.type not in ('backup', 'synchronization'):
            raise ValueError('Backup destination, path and type are required')
        path = PurePosixPath(data.rpath)
        if not path.is_absolute() or '..' in path.parts:
            raise ValueError('Backup destination must be an absolute path without parent traversal')
        ssh_mod.return_ssh_keys_path(server.ip, data.cred_id)
    else:
        if not data.s3_server or not data.bucket or not data.access_key or not data.secret_key:
            raise ValueError('S3 endpoint, bucket and credentials are required')
        endpoint_url(data.s3_server)


def create_git_backup_inv(data: GitBackupRequest, server_ip: str, service: str, del_job: int = 0, *, profile_options=None) -> int:
    require_feature(GIT_BACKUP)
    service_config_dir = sql.get_setting(service + '_dir')
    ssh_settings = ssh_mod.return_ssh_keys_path(server_ip, data.cred_id)
    inv = {"server": {"hosts": {}}}
    inv["server"]["hosts"][server_ip] = {
        "REPO": data.repo,
        "CONFIG_DIR": service_config_dir,
        "PERIOD": data.time,
        "INIT": data.init,
        "BRANCH": data.branch,
        "SERVICE": service,
        "DELJOB": del_job,
        **(profile_options or {}),
        "KEY": ssh_settings['key']
    }

    try:
        return installation_mod.run_ansible_thread(
            inv, [server_ip], 'git_backup', 'Git backup'
        )
    except Exception as e:
        raise Exception(f'error: {e}')


def create_backup(json_data: BackupRequest, is_api: bool) -> tuple:
    _validate_config('fs', json_data)
    if backup_sql.check_exists_backup(json_data.server_id, 'fs'):
        raise RoxywiConflictError('FS backup for this server already exists')

    with backup_scheduler.transaction():
        backup_scheduler.ensure_unique_server('fs', json_data.server_id)
        last_id = backup_sql.insert_backup_job(
            json_data.server_id, json_data.rserver, json_data.rpath, json_data.type,
            json_data.time, json_data.cred_id, json_data.description,
        )
        backup_scheduler.configure('fs', last_id, json_data.time)
        task_id = _schedule_receipt('fs', json_data.server_id, 'created')
    roxywi_common.logging('backup ', f'A new backup job for server {json_data.server_id} has been created', roxywi=1, login=1)
    if is_api:
        response = IdResponse(id=last_id).model_dump(mode='json')
    else:
        data = _render_backup_row('fs', last_id)
        response = IdDataResponse(data=data, id=last_id).model_dump(mode='json')
    response.update({'status': 'accepted', 'tasks_ids': [task_id]})
    return response, 202


def delete_backup(json_data: BackupRequest, backup_id: int) -> tuple:
    with backup_scheduler.transaction():
        schedule = backup_scheduler.ensure_editable('fs', backup_id)
        stored = backup_sql.get_backup(backup_id, 'fs')
        task_id = _schedule_receipt('fs', int(stored.server_id), 'deleted')
        profile_lifecycle.delete_backup('fs', backup_id)
        schedule.delete_instance()
    roxywi_common.logging('backup ', f'A backup job for server {json_data.server_id} has been deleted', roxywi=1, login=1)
    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202


def update_backup(json_data: BackupRequest, backup_id: int) -> tuple:
    _validate_config('fs', json_data)
    with backup_scheduler.transaction():
        schedule = backup_scheduler.ensure_editable('fs', backup_id)
        profile_lifecycle.update_backup('fs', backup_id, **json_data.model_dump(mode='json'))
        backup_scheduler.ensure_unique_server('fs', json_data.server_id, exclude_id=backup_id)
        backup_scheduler.configure('fs', backup_id, json_data.time, existing=schedule)
        task_id = _schedule_receipt('fs', json_data.server_id, 'updated')
    roxywi_common.logging('backup ', f'A backup job for server {json_data.server_id} has been updated', roxywi=1, login=1)
    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202


def create_s3_backup(data: S3BackupRequest, is_api: bool) -> tuple:
    _validate_config('s3', data)
    if backup_sql.check_exists_backup(data.server_id, 's3'):
        raise RoxywiConflictError('S3 backup for this server already exists')

    with backup_scheduler.transaction():
        backup_scheduler.ensure_unique_server('s3', data.server_id)
        last_id = backup_sql.insert_s3_backup_job(**data.model_dump(mode='json'))
        backup_scheduler.configure('s3', last_id, data.time)
        task_id = _schedule_receipt('s3', data.server_id, 'created')
    roxywi_common.logging('backup ', f'A new S3 backup job for server {data.server_id} has been created', roxywi=1, login=1)

    if is_api:
        response = IdResponse(id=last_id).model_dump(mode='json')
    else:
        temp = _render_backup_row('s3', last_id)
        response = IdDataResponse(id=last_id, data=temp).model_dump(mode='json')
    response.update({'status': 'accepted', 'tasks_ids': [task_id]})
    return response, 202


def update_s3_backup(data: S3BackupRequest, backup_id: int) -> tuple:
    _validate_config('s3', data)
    with backup_scheduler.transaction():
        schedule = backup_scheduler.ensure_editable('s3', backup_id)
        profile_lifecycle.update_backup('s3', backup_id, **data.model_dump(mode='json'))
        backup_scheduler.ensure_unique_server('s3', data.server_id, exclude_id=backup_id)
        backup_scheduler.configure('s3', backup_id, data.time, existing=schedule)
        task_id = _schedule_receipt('s3', data.server_id, 'updated')
    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202


def delete_s3_backup(data: S3BackupRequest, backup_id: int) -> tuple:
    with backup_scheduler.transaction():
        schedule = backup_scheduler.ensure_editable('s3', backup_id)
        stored = backup_sql.get_backup(backup_id, 's3')
        task_id = _schedule_receipt('s3', int(stored.server_id), 'deleted')
        profile_lifecycle.delete_backup('s3', backup_id)
        schedule.delete_instance()
    roxywi_common.logging('backup ', f'The S3 backup job for server {data.server_id} has been deleted', roxywi=1, login=1)
    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202


def create_git_backup(data: GitBackupRequest, is_api: bool) -> tuple:
    require_feature(GIT_BACKUP)
    server_ip = server_sql.get_server(data.server_id).ip
    service_name = service_sql.select_service_name_by_id(data.service_id).lower()
    try:
        with InstallationTasks._meta.database.atomic():
            last_id = backup_sql.insert_new_git(
                server_id=data.server_id, service_id=data.service_id, repo=data.repo,
                branch=data.branch, time=data.time, cred=data.cred_id,
                description=data.description,
            )
            task_id = create_git_backup_inv(data, server_ip, service_name)
        roxywi_common.logging(server_ip, 'A new git job has been created', roxywi=1, login=1, keep_history=1,
                              service=service_name)
    except Exception as e:
        raise Exception(e)

    if is_api:
        response = IdResponse(id=last_id).model_dump(mode='json')
    else:
        temp = _render_backup_row('git', last_id)
        response = IdDataResponse(id=last_id, data=temp).model_dump(mode='json')
    response.update({'status': 'accepted', 'tasks_ids': [task_id]})
    return response, 202


def update_git_backup(data: GitBackupRequest, backup_id: int) -> tuple:
    from app.modules.integrations.providers.git import options

    require_feature(GIT_BACKUP)
    with profile_lifecycle.locked_backup('git', backup_id) as (owning_group, server_id):
        roxywi_common.require_active_group_access(owning_group)
        if server_id != data.server_id:
            raise RoxywiConflictError('Create a separate Git backup for a different server')
        server = server_sql.get_server(server_id)
        service_name = service_sql.select_service_name_by_id(data.service_id).lower()
        profile_options = options(owning_group, backup_id, data.repo, data.branch)
        backup_sql.update_backup_job(
            backup_id, 'git', **data.model_dump(mode='json', exclude={'init'})
        )
        task_id = create_git_backup_inv(data, server.ip, service_name, profile_options=profile_options)
    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202


def delete_git_backup(data: GitBackupRequest, backup_id: int) -> tuple:
    require_feature(GIT_BACKUP)
    server_ip = server_sql.get_server(data.server_id).ip
    service_name = service_sql.select_service_name_by_id(data.service_id).lower()
    with backup_scheduler.transaction():
        task_id = create_git_backup_inv(data, server_ip, service_name, 1)
        profile_lifecycle.delete_backup('git', backup_id)

    return {'status': 'accepted', 'tasks_ids': [task_id]}, 202
