import base64
import importlib.util
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('roxywi_quickstart', ROOT / 'docker' / 'quickstart.py')
quickstart = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quickstart)


def test_generated_secrets_are_valid_private_and_persistent(tmp_path):
    path = tmp_path / '.env.quickstart'
    assert quickstart.prepare_environment(path)
    original = path.read_bytes()
    values = dict(line.split('=', 1) for line in original.decode().splitlines())
    cipher = Fernet(values['ROXYWI_SECRET_PHRASE'].encode())
    encrypted = cipher.encrypt(b'saved credential')
    assert len(base64.urlsafe_b64decode(values['ROXYWI_SECRET_PHRASE'])) == 32
    assert len(values['ROXYWI_SECRET_KEY']) >= 32
    assert len(values['ROXYWI_RABBITMQ_PASSWORD']) >= 12
    assert not quickstart.prepare_environment(path)
    assert path.read_bytes() == original
    assert cipher.decrypt(encrypted) == b'saved credential'
    if os.name == 'posix':
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('invalid', ['ROXYWI_VERSION=quickstart\n',
                                    ''.join(f'{key}=\n' for key in quickstart.KEYS)])
def test_incomplete_environment_is_not_replaced(tmp_path, invalid):
    path = tmp_path / '.env.quickstart'
    path.write_text(invalid, encoding='utf-8')
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match='Restore the existing secrets'):
        quickstart.prepare_environment(path)
    assert path.read_bytes() == original


def test_concurrent_initialization_cannot_overwrite_secrets(tmp_path):
    path = tmp_path / '.env.quickstart'

    def create():
        try:
            return quickstart.prepare_environment(path)
        except (FileExistsError, RuntimeError):
            # A concurrent writer may still be writing; a retry can read it later.
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: create(), range(8))) == 1
    original = path.read_bytes()
    assert not quickstart.prepare_environment(path)
    assert path.read_bytes() == original


def test_shell_secrets_cannot_override_quickstart(monkeypatch):
    for key in (*quickstart.KEYS, quickstart.PROJECT_KEY):
        monkeypatch.setenv(key, 'production-value')
    monkeypatch.setenv('DOCKER_HOST', 'test-docker-endpoint')
    calls = []
    monkeypatch.setattr(quickstart.subprocess, 'run', lambda args, **kwargs: calls.append((args, kwargs)))
    quickstart.run(quickstart.compose('config', '--quiet'))
    args, options = calls[0]
    assert not {*quickstart.KEYS, quickstart.PROJECT_KEY} & set(options['env'])
    assert options['env']['DOCKER_HOST'] == 'test-docker-endpoint'
    assert options['check'] is True
    assert args[args.index('--project-name') + 1] == 'roxywi-quickstart'
    assert args[args.index('--env-file') + 1] == str(quickstart.ENV_FILE)


@pytest.mark.parametrize('version', ['2.24.4', 'v2.39.0', '5.0.0'])
def test_compose_supports_port_override(monkeypatch, version):
    monkeypatch.setattr(quickstart, 'run', lambda *a, **kw: subprocess.CompletedProcess([], 0, version))
    quickstart.check_compose_version()


@pytest.mark.parametrize('version', ['2.24.3', '1.29.2', 'unknown'])
def test_unsupported_compose_fails_before_startup(monkeypatch, version):
    monkeypatch.setattr(quickstart, 'run', lambda *a, **kw: subprocess.CompletedProcess([], 0, version))
    with pytest.raises(RuntimeError, match='2.24.4'):
        quickstart.check_compose_version()


def test_stop_keeps_volumes_and_environment(tmp_path, monkeypatch):
    path = tmp_path / '.env.quickstart'
    quickstart.prepare_environment(path)
    original = path.read_bytes()
    monkeypatch.setattr(quickstart, 'ENV_FILE', path)
    monkeypatch.setattr(quickstart, 'check_compose_version', lambda: None)
    monkeypatch.setattr(quickstart.sys, 'argv', ['quickstart.py', 'stop'])
    calls = []
    monkeypatch.setattr(quickstart, 'run', lambda args: calls.append(args))
    quickstart.main()
    assert len(calls) == 1
    assert calls[0][-1] == 'down'
    assert '--volumes' not in calls[0]
    assert path.read_bytes() == original


def test_independent_checkouts_keep_distinct_compose_project_and_image(tmp_path, monkeypatch):
    targets = []
    for name in ('checkout-one', 'checkout-two'):
        checkout = tmp_path / name
        path = checkout / 'docker' / '.env.quickstart'
        path.parent.mkdir(parents=True)
        monkeypatch.setattr(quickstart, 'ROOT', checkout)
        monkeypatch.setattr(quickstart, 'ENV_FILE', path)
        assert quickstart.prepare_environment(path)
        original = path.read_bytes()
        values = quickstart.read_environment(path)
        start = quickstart.compose('up')
        project = start[start.index('--project-name') + 1]
        assert project == values[quickstart.PROJECT_KEY]
        assert values['ROXYWI_VERSION'] == project.removeprefix('roxywi-')
        for action in ('status', 'logs', 'exec', 'down'):
            args = quickstart.compose(action)
            assert args[args.index('--project-name') + 1] == project
        assert not quickstart.prepare_environment(path)
        assert path.read_bytes() == original
        assert quickstart.compose('up') == start
        targets.append((project, values['ROXYWI_VERSION']))
    assert targets[0][0] != targets[1][0]
    assert targets[0][1] != targets[1][1]


def test_legacy_environment_keeps_project_and_existing_secrets(tmp_path, monkeypatch):
    path = tmp_path / '.env.quickstart'
    values = dict(zip(quickstart.KEYS, ('quickstart', 'https://localhost:8443',
                                      'existing-key', 'existing-phrase', 'existing-password')))
    path.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
    original = path.read_bytes()
    monkeypatch.setattr(quickstart, 'ENV_FILE', path)
    assert not quickstart.prepare_environment(path)
    assert path.read_bytes() == original
    for action in ('up', 'ps', 'logs', 'exec', 'down'):
        args = quickstart.compose(action)
        assert args[args.index('--project-name') + 1] == 'roxywi-quickstart'


@pytest.mark.parametrize('damage', ['invalid', 'missing', 'mismatched-image'])
def test_invalid_project_does_not_fall_back_to_legacy(tmp_path, monkeypatch, damage):
    path = tmp_path / '.env.quickstart'
    quickstart.prepare_environment(path)
    values = quickstart.read_environment(path)
    if damage == 'invalid':
        values[quickstart.PROJECT_KEY] = 'roxywi-quickstart'
    elif damage == 'missing':
        del values[quickstart.PROJECT_KEY]
    else:
        values['ROXYWI_VERSION'] = 'quickstart'
    path.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
    original = path.read_bytes()
    monkeypatch.setattr(quickstart, 'ENV_FILE', path)
    with pytest.raises(RuntimeError, match='invalid quick-start project identity'):
        quickstart.compose('down')
    with pytest.raises(RuntimeError, match='invalid quick-start project identity'):
        quickstart.prepare_environment(path)
    assert path.read_bytes() == original
