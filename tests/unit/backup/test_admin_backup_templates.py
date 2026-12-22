from types import SimpleNamespace

import pytest

from app.modules.roxywi.class_models import EscapedString


def _remote_backup():
    return SimpleNamespace(
        id=1,
        server_id='1',
        rserver='backup.example.test',
        rpath='/srv/backup',
        type='backup',
        time='daily',
        cred_id=1,
        description='Remote backup',
    )


def _s3_backup():
    return SimpleNamespace(
        id=2,
        server_id=1,
        server='server-1',
        s3_server='s3.example.test',
        bucket='configs',
        time='daily',
        description='S3 backup',
    )


def _git_backup():
    return SimpleNamespace(
        id=3,
        server_id_id=1,
        service_id=1,
        time='daily',
        repo='ssh://git.example.test/configs.git',
        branch='main',
        cred_id=1,
        description='Git backup',
    )


def _render_backup_tab(app, **overrides):
    context = dict(
        lang='en',
        is_needed_tool=True,
        git_available=True,
        api_available=True,
        can_manage=True,
        servers={1: 'server-1'},
        services={1: 'haproxy'},
        credentials={1: 'Team SSH'},
        display_value=EscapedString.display_value,
        backups=[_remote_backup()],
        s3_backups=[_s3_backup()],
        gits=[_git_backup()],
    )
    context.update(overrides)
    return app.jinja_env.get_template('include/admin_backup.html').render(**context)


def test_backup_tab_renders_nested_action_templates_with_imported_language(app):
    rendered = _render_backup_tab(app)

    assert rendered.count('admin-actions-toggle') == 3
    assert rendered.count('backup-clone') == 2
    assert rendered.count('backup-delete"') == 3
    assert 'git-table-3' in rendered
    assert 'Daily' in rendered


@pytest.mark.parametrize(('kind', 'job', 'target'), [
    ('fs', _remote_backup(), 'backup.example.test'),
    ('s3', _s3_backup(), 'configs'),
    ('git', _git_backup(), 'ssh://git.example.test/configs.git'),
])
def test_backup_ajax_rows_match_the_initial_list(app, kind, job, target):
    row = app.jinja_env.get_template('ajax/new_backup.html').render(
        kind=kind, jobs=[job], can_manage=True, api_available=True, lang='ru', servers={1: 'server-1'},
        services={1: 'haproxy'}, credentials={1: 'Team SSH'}, display_value=EscapedString.display_value,
    )
    assert row.strip() in _render_backup_tab(app, lang='ru')
    assert target in row
    assert 'admin-actions-menu' in row
    assert 'Ежедневно' in row


def test_group_admin_has_read_only_lists_and_no_dialogs(app):
    rendered = _render_backup_tab(app, can_manage=False)
    assert 'backup.example.test' in rendered
    assert 'admin-actions-toggle' not in rendered
    assert 'backup-editors' not in rendered
    assert 'backup-add' not in rendered


def test_storage_jobs_without_api_access_keep_web_actions_only(app):
    rendered = _render_backup_tab(app, git_available=False, api_available=False)
    assert 'backup-add-table' in rendered
    assert 'backup-clone' in rendered
    assert 'class="admin-action-item backup-edit"' not in rendered
    assert 'admin-action-item-danger' not in rendered


def test_legacy_job_can_be_cloned_but_not_modified_before_migration(app):
    job = _remote_backup()
    job.schedule_state = {'migration_required': True}
    rendered = _render_backup_tab(app, backups=[job], s3_backups=[], gits=[])
    assert 'backup-clone' in rendered
    assert 'class="admin-action-item backup-edit"' not in rendered
    assert 'admin-action-item-danger' not in rendered


@pytest.mark.parametrize('missing', ['git_available', 'is_needed_tool'])
def test_git_unavailable_keeps_both_storage_backends(app, missing):
    rendered = _render_backup_tab(app, **{missing: False})
    assert 'git-add-table' not in rendered
    assert 'git-table-3' not in rendered
    assert 'backup-table-1' in rendered
    assert 's3-backup-table-2' in rendered


def test_backup_schedule_status_shows_migration_and_run_history(app):
    backup = _remote_backup()
    backup.schedule_state = {'migration_required': True}
    template = app.jinja_env.get_template('include/backup_schedule_status.html')
    assert 'Waiting for schedule migration' in template.render(b=backup)
    backup.schedule_state = {'migration_required': False, 'next_run_at': '2026-09-17T00:00:00Z',
                             'retry_at': None, 'last_task_id': 42, 'last_status': 'failed'}
    rendered = template.render(b=backup)
    assert '2026-09-17 00:00:00 UTC' in rendered
    assert 'failed (operation #42)' in rendered
