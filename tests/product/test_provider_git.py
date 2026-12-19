from pathlib import Path
import pytest
import yaml

from app.modules.db.db_model import GitSetting, Server
from app.modules.integrations.providers.git import options
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_git_profile(product):
    repo = 'ssh://git@git.example.test:2222/owner/repo.git'
    server = Server.create(hostname='git-test', ip='192.0.2.181', group_id='1')
    job = GitSetting.create(server_id=server, time='daily', description='test', cred_id=1,
                            service_id=1, repo=repo, branch='main')
    assert not options(1, job.id, repo, 'main')
    disable = bind('git', job.id, host='git.example.test', username='git', port=2222)
    assert options(1, job.id, repo, 'main')['PROFILE_PORT'] == 2222
    with pytest.raises(RoxywiValidationError):
        options(1, job.id, 'git@other.test:owner/repo', 'main')
    disable()
    with pytest.raises(RoxywiConflictError):
        options(1, job.id, repo, 'main')
    tasks = yaml.safe_load(Path('app/scripts/ansible/roles/git_backup.yml').read_text())[0]['tasks']
    cron = next(t['cron'] for t in tasks if t.get('name') == 'Schedule pushes to the approved Git remote')
    assert 'StrictHostKeyChecking=yes' in cron['job'] and 'REPO | quote' in cron['job']


def test_git_update_queues_pinned_options_under_owner_transaction(product, product_client, monkeypatch):
    from app.modules.service import backup

    repo = 'ssh://git@git.example.test:2222/owner/repo.git'
    node = product.server
    job = GitSetting.create(server_id=node, time='daily', description='test', cred_id=node.cred_id,
                            service_id=1, repo=repo, branch='main')
    bind('git', job.id, host='git.example.test', username='git', port=2222)
    queued = []

    def queue(data, host, service, *, profile_options):
        assert product.db.in_transaction()
        assert GitSetting.get_by_id(job.id).branch == 'reviewed'
        queued.append((host, service, profile_options))
        return 731

    monkeypatch.setattr(backup, 'create_git_backup_inv', queue)
    response = product_client.put(f'/api/server/backup/git/{job.id}', json=dict(
        server_id=node.server_id, service_id=1, repo=repo, branch='reviewed',
        time='weekly', cred_id=node.cred_id,
    ))
    assert response.status_code == 202, response.get_json()
    assert response.get_json() == {'status': 'accepted', 'tasks_ids': [731]}
    host, service, options_to_apply = queued[0]
    assert (host, service) == (node.ip, 'haproxy')
    assert options_to_apply['PROFILE_PORT'] == 2222
    assert options_to_apply['PROFILE_GIT'] is True
