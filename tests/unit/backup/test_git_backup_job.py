import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

ROLE = Path(__file__).resolve().parents[3] / 'app/scripts/ansible/roles/git_backup.yml'


@pytest.fixture
def repository(tmp_path):
    env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.test',
           'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.test'}
    for name in ('GIT_SSH', 'GIT_SSH_COMMAND'):
        env.pop(name, None)
    working = tmp_path / 'configs'
    remote = tmp_path / 'backup.git'
    working.mkdir()

    def git(*args, cwd=working):
        return subprocess.run(['git', *args], cwd=cwd, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    git('init', '--bare', '--initial-branch=main', str(remote))
    git('init', '--initial-branch=main')
    git('remote', 'add', 'origin', str(remote))
    config = working / 'service.cfg'
    config.write_text('before\n')
    git('add', '--all', '.')
    git('commit', '-m', 'Initial backup')
    git('push', '--set-upstream', 'origin', 'main')
    play = yaml.safe_load(ROLE.read_text())[0]
    env_jinja = Environment()
    env_jinja.filters['quote'] = shlex.quote
    command = env_jinja.from_string(play['vars']['backup_command']).render(CONFIG_DIR=str(working), BRANCH='main')

    def run(**overrides):
        return subprocess.run(['/bin/sh', '-c', command], check=False, cwd=tmp_path, env={**env, **overrides},
                              capture_output=True, text=True)

    def remote_head():
        return git('--git-dir', str(remote), 'rev-parse', 'refs/heads/main')

    return working, remote, config, git, run, remote_head


def test_unchanged_run_retries_failed_push(repository):
    _working, remote, config, git, run, remote_head = repository
    original = remote_head()
    config.write_text('after\n')
    offline = remote.with_suffix('.offline')
    remote.rename(offline)
    failed = run()
    assert failed.returncode != 0
    pending = git('rev-parse', 'HEAD')
    assert pending != original
    assert git('show', 'HEAD:service.cfg') == 'after'
    offline.rename(remote)
    assert remote_head() == original

    retry = run()
    assert retry.returncode == 0, retry.stderr
    assert remote_head() == pending
    assert git('rev-parse', 'HEAD') == pending
    assert run().returncode == 0
    assert git('rev-parse', 'HEAD') == pending


def test_commit_failure_does_not_push_older_pending_commit(repository):
    working, _remote, config, git, run, remote_head = repository
    original = remote_head()
    config.write_text('pending\n')
    git('add', '--all', '.')
    git('commit', '-m', 'Pending backup')
    pending = git('rev-parse', 'HEAD')
    config.write_text('uncommitted\n')
    hook = working / '.git/hooks/pre-commit'
    hook.write_text('#!/bin/sh\nexit 1\n')
    hook.chmod(0o755)
    assert run().returncode != 0
    assert git('rev-parse', 'HEAD') == pending
    assert remote_head() == original


def test_staging_failure_does_not_push_older_pending_commit(repository):
    working, _remote, config, git, run, remote_head = repository
    original = remote_head()
    config.write_text('pending\n')
    git('add', '--all', '.')
    git('commit', '-m', 'Pending backup')
    pending = git('rev-parse', 'HEAD')
    (working / '.git/index.lock').touch()
    assert run().returncode != 0
    assert git('rev-parse', 'HEAD') == pending
    assert remote_head() == original


def test_changed_config_is_committed_and_pushed(repository):
    _working, _remote, config, git, run, remote_head = repository
    original = remote_head()
    config.write_text('healthy change\n')
    assert run().returncode == 0
    assert remote_head() == git('rev-parse', 'HEAD')
    assert remote_head() != original
    assert git('show', 'HEAD:service.cfg') == 'healthy change'


def test_staged_diff_error_is_not_treated_as_a_change(repository, tmp_path):
    _working, _remote, config, git, run, remote_head = repository
    original = remote_head()
    config.write_text('pending\n')
    git('add', '--all', '.')
    git('commit', '-m', 'Pending backup')
    pending = git('rev-parse', 'HEAD')
    config.write_text('later change\n')
    # Inject a diff command error; all other operations still use real Git.
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    shim = bin_dir / 'git'
    shim.write_text('#!/bin/sh\nif [ "$1" = diff ]; then exit 128; fi\nexec "$REAL_GIT" "$@"\n')
    shim.chmod(0o755)
    result = run(PATH=f"{bin_dir}:{os.environ['PATH']}", REAL_GIT=shutil.which('git'))
    assert result.returncode == 128
    assert git('rev-parse', 'HEAD') == pending
    assert remote_head() == original


@pytest.mark.parametrize('initialize, existing', [(True, False), (False, True), (True, True)])
def test_scheduled_ssh_retry_uses_repository_identity(repository, tmp_path, initialize, existing):
    working, remote, config, git, run, remote_head = repository
    # A local SSH stub accepts only the expected key and verified host-key
    # options; it then runs git-receive-pack on the disposable local remote.
    # No actual SSH connection or real key is required.
    bin_dir = tmp_path / 'ssh-bin'
    bin_dir.mkdir()
    log = tmp_path / 'ssh-args'
    key = '/home/backup/.ssh/git_haproxy_key' if not existing else '/operator/custom-key'
    stub = bin_dir / 'ssh'
    stub.write_text(r"""#!/usr/bin/env python3
import json, os, shlex, sys
args = sys.argv[1:]
with open(os.environ['SSH_ARGS'], 'a') as log:
    log.write(json.dumps(args) + '\n')
assert '-i' in args and args[args.index('-i') + 1] == os.environ['EXPECTED_KEY']
assert 'StrictHostKeyChecking=yes' in args
command = shlex.split(args[-1])
assert command == ['git-receive-pack', os.environ['TEST_REMOTE']]
os.execvp(command[0], command)
""")
    stub.chmod(0o755)
    git('remote', 'set-url', 'origin', 'ssh://git@example.test' + str(remote))
    if existing:
        git('config', '--local', 'core.sshCommand', f'ssh -o StrictHostKeyChecking=yes -i {key}')
    env = Environment()
    env.filters['quote'] = shlex.quote
    tasks = yaml.safe_load(ROLE.read_text())[0]['tasks']
    settings = {'INIT': initialize, 'register_name': {'stat': {'exists': existing}},
                'ansible_user': 'backup', 'backup_home': '/home/backup', 'SERVICE': 'haproxy', 'CONFIG_DIR': str(working)}
    # Execute the real rendered repository-local configuration task only
    # when its playbook guard applies; existing repositories retain theirs.
    for task in tasks:
        if task['name'] == 'Configure Git backup SSH identity':
            if env.compile_expression(task['when'])(**settings):
                args = [env.from_string(arg).render(**settings) for arg in task['command']['argv']]
                git(*args[1:])
    ssh_env = dict(PATH=f"{bin_dir}:{os.environ['PATH']}", GIT_SSH_VARIANT='ssh',
                   SSH_AUTH_SOCK='', SSH_ARGS=str(log), EXPECTED_KEY=key, TEST_REMOTE=str(remote))
    if not existing:
        push = next(task['shell'] for task in tasks if task['name'] == 'Git add push')
        command = env.from_string(push).render(CONFIG_DIR=str(working), BRANCH='main')
        initial_env = {name: value for name, value in os.environ.items()
                       if name not in ('GIT_SSH', 'GIT_SSH_COMMAND')}
        initial = subprocess.run(['/bin/sh', '-c', command], env={**initial_env, **ssh_env},
                                 capture_output=True, text=True)
        assert initial.returncode == 0, initial.stderr
        assert key in json.loads(log.read_text().splitlines()[-1])
    original = remote_head()
    config.write_text('pending over SSH\n')
    git('add', '--all', '.')
    git('commit', '-m', 'Pending SSH backup')
    pending = git('rev-parse', 'HEAD')
    result = run(**ssh_env)
    assert result.returncode == 0, result.stderr
    assert remote_head() == pending != original
    assert git('rev-parse', 'HEAD') == pending
    args = json.loads(log.read_text().splitlines()[-1])
    assert key in args
    if existing:
        assert git('config', '--local', 'core.sshCommand') == f'ssh -o StrictHostKeyChecking=yes -i {key}'
    else:
        assert 'IdentitiesOnly=yes' in args


def test_generated_inventory_keeps_git_and_cron_on_backup_account(tmp_path, monkeypatch, repository):
    from types import SimpleNamespace

    from ansible.executor.task_executor import TaskExecutor
    from ansible.inventory.manager import InventoryManager
    from ansible.parsing.dataloader import DataLoader
    from ansible.playbook.play import Play
    from ansible.plugins.loader import init_plugin_loader
    from ansible.template import Templar
    from ansible.vars.manager import VariableManager
    from app.modules.service import installation

    working, remote, config, git, _run, remote_head = repository
    backup_home = tmp_path / 'backup-home'
    root_home = tmp_path / 'root-home'
    for home in (backup_home, root_home):
        (home / '.ssh').mkdir(parents=True)
    (backup_home / '.ssh/known_hosts').write_text('example.test verified-host-key\n')
    host = '192.0.2.10'
    backup_user = 'backup'
    init_plugin_loader()
    monkeypatch.setattr(installation, 'ANSIBLE_PRIVATE_DATA_DIR', str(tmp_path / 'private'))
    monkeypatch.setattr(installation, 'ANSIBLE_INVENTORY_DIR', str(tmp_path / 'private/inventory'))
    monkeypatch.setattr(installation, '_install_ansible_collections', lambda: None)
    monkeypatch.setattr(installation, '_install_ansible_roles', lambda _role: None)
    monkeypatch.setattr(installation.sql, 'get_setting', lambda _name: '')
    monkeypatch.setattr(installation, 'return_ssh_keys_path', lambda _host: dict(
        enabled=True, key='', password='', user=backup_user, port=22))
    monkeypatch.setattr(installation.server_mod, 'start_ssh_agent',
                        lambda: {'pid': 100, 'socket': str(tmp_path / 'fake-agent')})
    monkeypatch.setattr(installation.server_mod, 'stop_ssh_agent', lambda _agent: None)
    monkeypatch.setattr(installation.server_mod, 'add_key_to_agent', lambda *_args: None)

    observed = {}
    class CapturedInventory(Exception):
        pass

    def capture(**kwargs):
        loader = DataLoader()
        inventory = InventoryManager(loader=loader, sources=[kwargs['inventory']])
        manager = VariableManager(loader=loader, inventory=inventory)
        play = Play.load(yaml.safe_load(ROLE.read_text())[0], variable_manager=manager, loader=loader)
        remote_host = inventory.get_host(host)
        assert remote_host.get_vars()['ansible_become'] is True
        assert remote_host.get_vars()['ansible_user'] == backup_user
        for block in play.compile():
            for task in block.block:
                if not task.name:
                    continue
                variables = manager.get_vars(play=play, host=remote_host, task=task)
                variables['ansible_facts']['getent_passwd'] = {
                    backup_user: ['x', '1001', '1001', '', str(backup_home), '/bin/sh'],
                }
                variables['backup_home'] = str(backup_home)
                variables['backup_gid'] = '1001'
                templar = Templar(loader=loader, variables=variables)
                executor = object.__new__(TaskExecutor)
                executor._task = task
                executor._play_context = SimpleNamespace(set_become_plugin=lambda _name: None)
                executor._get_become = lambda method: SimpleNamespace(name=method, require_tty=False)
                conn = SimpleNamespace(has_tty=True)
                conn.set_become_plugin = lambda plugin: setattr(conn, 'become', plugin)
                executor._set_become_plugin(variables, templar, conn)
                observed[task.name] = (conn.become is not None, templar.template(task.args))
        raise CapturedInventory

    monkeypatch.setattr(installation, '_ansible_runner', lambda: SimpleNamespace(run=capture))
    values = dict(REPO='ssh://git@example.test' + str(remote), CONFIG_DIR=str(working),
                  PERIOD='daily', INIT=True, BRANCH='main', SERVICE='haproxy', DELJOB=False, KEY='')
    with pytest.raises(CapturedInventory):
        installation.run_ansible({'server': {'hosts': {host: values}}}, [host], 'git_backup')

    # Ansible's real connection-variable precedence must defeat the inventory
    # become override for *every* Git action. Cron remains privileged but names
    # the destination account explicitly, also removing the legacy root entry.
    for name in ('Git init', 'Git configure', 'Add dir exception', 'Git add remote',
                 'Configure Git backup SSH identity', 'Git add push'):
        assert not observed[name][0], name
    assert observed['Install git'][0]
    assert observed['Copy ssh file'][0]
    assert observed['Creates git job'][0]
    schedule = observed['Creates git job'][1]
    assert schedule['dest'] == '/etc/cron.d/roxy-wi-git-backup-haproxy'
    assert schedule['owner'] == 'root' and schedule['unsafe_writes'] is False
    assert schedule['content'].splitlines()[1].startswith('@daily backup ')
    assert observed['Removes git backup job'][1]['path'] == schedule['dest']
    assert observed['Remove legacy backup account git job'][1]['user'] == backup_user
    assert observed['Remove legacy root git backup job'][1]['user'] == 'root'
    assert observed['Remove legacy root git backup job'][1]['state'] == 'absent'
    assert list(observed).index('Creates git job') < list(observed).index('Remove legacy root git backup job')

    # Run real Git against a local bare remote via SSH stub. The stub accepts
    # only a home holding the verified host key; the simulated root has none.
    bin_dir = tmp_path / 'account-bin'
    bin_dir.mkdir()
    stub = bin_dir / 'ssh'
    stub.write_text(r"""#!/usr/bin/env python3
import os, pathlib, shlex, sys
args = sys.argv[1:]
home = pathlib.Path(os.environ['HOME'])
assert (home / '.ssh/known_hosts').read_text() == 'example.test verified-host-key\n'
assert 'StrictHostKeyChecking=yes' in args
assert args[args.index('-i') + 1] == str(home / '.ssh/git_haproxy_key')
command = shlex.split(args[-1])
assert command == ['git-receive-pack', os.environ['TEST_REMOTE']]
os.execvp(command[0], command)
""")
    stub.chmod(0o755)
    git('remote', 'set-url', 'origin', values['REPO'])
    identity = observed['Configure Git backup SSH identity'][1]['argv']
    git(*identity[1:])
    env = {**os.environ, 'PATH': f"{bin_dir}:{os.environ['PATH']}", 'GIT_SSH_VARIANT': 'ssh',
           'SSH_AUTH_SOCK': '', 'TEST_REMOTE': str(remote), 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'HOME': str(backup_home)}
    for key in ('GIT_SSH_COMMAND', 'GIT_SSH'):
        env.pop(key, None)
    initial = subprocess.run(['/bin/sh', '-c', observed['Git add push'][1]['_raw_params']],
                             env=env, capture_output=True, text=True)
    assert initial.returncode == 0, initial.stderr
    rejected = subprocess.run(['/bin/sh', '-c', observed['Git add push'][1]['_raw_params']],
                              env={**env, 'HOME': str(root_home)}, capture_output=True, text=True)
    assert rejected.returncode != 0
    # Run the rendered cron command under the selected account's home, not
    # a separately synthesized command.
    def scheduled_run():
        return subprocess.run(['/bin/sh', '-c', schedule['content'].splitlines()[1].split(' ', 2)[2]],
                              env={**env, 'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.test',
                                   'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.test'},
                              capture_output=True, text=True)

    original = remote_head()
    config.write_text('pending backup\n')
    offline = remote.with_suffix('.offline')
    remote.rename(offline)
    assert scheduled_run().returncode != 0
    pending = git('rev-parse', 'HEAD')
    assert pending != original
    offline.rename(remote)
    assert scheduled_run().returncode == 0
    assert remote_head() == pending
    assert git('rev-parse', 'HEAD') == pending


def test_schedule_account_change_and_failed_replacement_preserve_working_job(tmp_path):
    """Use the real playbook's rendered tasks and simulate remote cron writes."""
    from ansible.parsing.dataloader import DataLoader
    from ansible.playbook.conditional import Conditional
    from ansible.template import Templar
    from ansible.plugins.loader import init_plugin_loader

    init_plugin_loader()
    play = yaml.safe_load(ROLE.read_text())[0]
    tasks = play['tasks']
    marker = 'Git backup haproxy configs'
    legacy = {('root', marker): 'old root cron', ('operator', marker): 'old user cron',
              ('root', 'unrelated'): 'keep me'}
    system = {}
    path = '/etc/cron.d/roxy-wi-git-backup-haproxy'
    relevant = {'Validate Git backup schedule', 'Creates git job', 'Remove legacy root git backup job',
                'Remove legacy backup account git job', 'Removes git backup job'}
    loader = DataLoader()

    def apply(account, period, *, deleting=False, fail_write=False):
        variables = {**play['vars'], 'ansible_user': account, 'PERIOD': period,
                     'SERVICE': 'haproxy', 'CONFIG_DIR': '/etc/haproxy', 'BRANCH': 'main', 'DELJOB': deleting}
        templar = Templar(loader=loader, variables=variables)

        def matches(expressions):
            c = Conditional(loader=loader)
            c.when = [expressions] if isinstance(expressions, str) else expressions
            return c.evaluate_conditional(templar, variables)

        for task in tasks:
            if task['name'] not in relevant or not matches(task.get('when', [])):
                continue
            if 'assert' in task:
                if not matches(task['assert']['that']):
                    raise ValueError('invalid schedule')
            elif 'copy' in task:
                args = templar.template(task['copy'])
                assert not args['unsafe_writes']
                # Simulate the atomic copy failing before replacement, so
                # neither the existing system schedule nor old crontab changes.
                if fail_write:
                    raise OSError('simulated cron file write failure')
                system[args['dest']] = args['content']
            elif 'cron' in task:
                args = templar.template(task['cron'])
                assert args['state'] == 'absent'
                legacy.pop((args['user'], args['name']), None)
            elif 'file' in task:
                args = templar.template(task['file'])
                assert args['state'] == 'absent'
                system.pop(args['path'], None)

    before = legacy.copy()
    with pytest.raises(ValueError):
        apply('operator', 'fortnightly')
    assert legacy == before and not system
    with pytest.raises(OSError):
        apply('operator', 'daily', fail_write=True)
    assert legacy == before and not system

    apply('operator', 'daily')
    assert legacy == {('root', 'unrelated'): 'keep me'}
    assert list(system) == [path]
    assert system[path].splitlines()[1].startswith('@daily operator ')
    previous = system.copy()
    with pytest.raises(OSError):
        apply('newoperator', 'weekly', fail_write=True)
    assert system == previous
    for _ in range(2):
        apply('newoperator', 'weekly')
        assert list(system) == [path]
        assert system[path].splitlines()[1].startswith('@weekly newoperator ')
        assert legacy == {('root', 'unrelated'): 'keep me'}
    apply('newoperator', 'weekly', deleting=True)
    assert not system
    assert legacy == {('root', 'unrelated'): 'keep me'}
