import hashlib
from pathlib import Path

import pytest

from app.modules.service.haproxy_releases import (
    Target, native_choices, optional_source, requested_series, validate_native,
)

DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
UBUNTU = Target('ubuntu', '26.04', 'resolute', 'aarch64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')


def test_existing_configured_version_takes_priority():
    choices = {entry['version']: entry for entry in native_choices(DEBIAN, ['1:3.4.10-1~bpo13+1', '3.0.12-1'])}
    assert choices['3.4']['availability'] == 'configured'
    assert choices['3.0']['availability'] == 'configured'
    assert choices['3.2']['availability'] == 'optional_source'
    assert choices['2.8']['availability'] == 'unavailable'
    assert validate_native(DEBIAN, ['3.4.10'], '3.4', False) == ('3.4', {})


def test_source_is_selected_by_series_and_exact_target():
    series, source = validate_native(DEBIAN, [], '3.2', True)
    assert series == '3.2'
    assert source['suite'] == 'trixie-backports-3.2'
    assert source['source'].endswith('-32.sources')
    assert validate_native(UBUNTU, [], '3.4', True)[1]['suite'] == 'resolute'
    assert optional_source(Target('ubuntu', '24.04', 'noble', 'amd64', 'apt'), '3.4') is None
    assert optional_source(Target('debian', '13', 'trixie', 'riscv64', 'apt'), '3.4') is None


def test_bundled_ubuntu_ppa_key_matches_approved_digest():
    _, source = validate_native(UBUNTU, [], '3.4', True)
    role = Path(__file__).resolve().parents[3] / 'app/scripts/ansible/roles/haproxy'
    key = (role / 'files/vbernat-haproxy-3.4.asc').read_bytes()
    assert hashlib.sha256(key).hexdigest() == source['sha256']


def test_native_default_and_unsupported_or_missing_consent():
    assert validate_native(ROCKY, [], 'system', False) == ('system', {})
    assert validate_native(ROCKY, ['2.8.15'], '2.8.1-1', False) == ('2.8', {})
    with pytest.raises(ValueError, match='not supported'):
        validate_native(ROCKY, ['3.4.10'], '3.4', True)
    with pytest.raises(ValueError, match='explicit authorization'):
        validate_native(DEBIAN, [], '3.4', False)
    with pytest.raises(ValueError, match='not available'):
        validate_native(ROCKY, [], '3.4', False)
    with pytest.raises(ValueError, match='not available'):
        validate_native(Target('', '', '', 'amd64', ''), [], 'system', False)
    with pytest.raises(ValueError):
        requested_series('system', 'docker')


def test_reads_os_release_values_as_data_and_keeps_only_package_metadata():
    from app.modules.service.haproxy_target import parse_target

    target, versions = parse_target(
        'ID="debian"\nVERSION_ID="13"\nVERSION_CODENAME=trixie\nRW_ARCH=x86_64\n'
        'RW_PM=apt\nRW_VERSION=1:3.0.12-2\nUNRELATED="ignored"\n'
    )
    assert target == DEBIAN
    assert versions == ['1:3.0.12-2']
    assert not parse_target('ID="unknown"\nRW_PM=apt')[0].native_known


def test_container_series_are_separate_and_tied_to_target_architecture():
    from app.modules.service.haproxy_releases import container_choices, container_image

    stable_series, stable = container_image(DEBIAN, '3.4', 'docker')
    newest_series, newest = container_image(DEBIAN, '3.5', 'docker')
    assert stable_series == '3.4' and ':3.4.10@sha256:' in stable
    assert newest_series == '3.5' and ':3.5.1@sha256:' in newest
    assert stable != newest
    unsupported = Target('debian', '13', 'trixie', 'riscv64', 'apt')
    assert not container_choices(unsupported, 'docker')
    assert not container_choices(Target('rocky', '10.0', 'red', 'x86_64', 'dnf'), 'podman')


def test_source_consent_identifies_server_release_target_and_source_metadata():
    from app.modules.service.haproxy_releases import source_consent
    target = DEBIAN
    source = optional_source(target, '3.4').inventory('3.4')
    consent = source_consent(11, '192.0.2.11', 'a' * 32, target, '3.4', source)
    assert consent == source_consent('11', '192.0.2.11', 'a' * 32, target, '3.4', dict(reversed(list(source.items()))))
    for args in [(12, '192.0.2.11', 'a' * 32, target, '3.4', source),
                 (11, '192.0.2.12', 'a' * 32, target, '3.4', source),
                 (11, '192.0.2.11', 'b' * 32, target, '3.4', source),
                 (11, '192.0.2.11', 'a' * 32, UBUNTU, '3.4', source),
                 (11, '192.0.2.11', 'a' * 32, target, '3.5', source),
                 (11, '192.0.2.11', 'a' * 32, target, '3.4', dict(source, sha256='new'))]:
        assert source_consent(*args) != consent


def test_catalog_is_standalone_for_disposable_apt_targets(tmp_path):
    """Use the same isolated import as the native APT integration script."""
    import shutil
    import subprocess
    import sys
    from app.modules.service import haproxy_releases

    catalog = tmp_path / 'catalog.py'
    shutil.copyfile(haproxy_releases.__file__, catalog)
    subprocess.run([sys.executable, '-I', '-S', '-c', """
import importlib.util
import sys
spec = importlib.util.spec_from_file_location('haproxy_releases', sys.argv[1])
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)
for distro, version, codename, suite in [
        ('debian', '13', 'trixie', 'trixie-backports-3.4'),
        ('ubuntu', '26.04', 'resolute', 'resolute')]:
    target = catalog.Target(distro, version, codename, 'x86_64', 'apt')
    series, source = catalog.validate_native(target, [], '3.4', True)
    assert series == '3.4' and source['suite'] == suite
    try:
        catalog.validate_native(target, [], '3.4', False)
    except catalog.ReleaseSelectionError as error:
        assert 'explicit authorization' in error.public_message
    else:
        raise AssertionError('Unapproved source accepted')
assert 'app' not in sys.modules
""", str(catalog)], check=True, cwd=tmp_path)


@pytest.mark.parametrize('dnf_version', [4, 5])
@pytest.mark.parametrize('use_sudo', [False, True])
def test_dnf_package_probe_and_install_query_keep_each_record(tmp_path, dnf_version, use_sudo):
    """Emulate both DNF interfaces at the actual command boundary."""
    import os
    import shutil
    import subprocess

    import yaml
    from app.modules.service.haproxy_target import TARGET_COMMAND, parse_target

    def executable(name, script):
        path = tmp_path / name
        path.write_text(script)
        path.chmod(0o755)

    executable('uname', '#!/bin/sh\nprintf "x86_64\\n"\n')
    executable('grep', '#!/bin/sh\nprintf "ID=fedora\\nVERSION_ID=42\\n"\n')
    executable('sudo', '#!/bin/sh\nshift\nexec "$@"\n' if use_sudo else '#!/bin/sh\nexit 1\n')
    (tmp_path / 'sed').symlink_to(shutil.which('sed'))
    executable('dnf', r'''#!/usr/bin/python3
import os, sys
args=sys.argv[1:]
version=int(os.environ['FAKE_DNF_VERSION'])
if not any(x.startswith('--arch=') for x in args):
    if version == 5 or not any(x.startswith('--archlist=') for x in args): sys.exit(2)
fmt=next(x.split('=',1)[1] for x in args if x.startswith('--queryformat='))
for package in ('3.4.9', '3.4.10') if args[-1]=='haproxy-3.4.*' else ('3.2.18', '3.4.10'):
    record=fmt.replace('%{epoch}','0').replace('%{version}',package).replace('%{release}','2.fc42').replace('%{name}','haproxy').replace('%{arch}','x86_64').replace(r'\n','\n')
    sys.stdout.write(record + ('\n' if version == 4 else ''))
''')
    env = dict(os.environ, PATH=str(tmp_path), FAKE_DNF_VERSION=str(dnf_version))
    result = subprocess.run(['/bin/sh', '-c', TARGET_COMMAND], env=env, capture_output=True, text=True, check=True)
    target, versions = parse_target(result.stdout)
    assert target.manager == 'dnf' and target.architecture == 'x86_64'
    assert versions == ['0:3.2.18-2.fc42', '0:3.4.10-2.fc42']
    choices = {entry['version']: entry['availability'] for entry in native_choices(target, versions)}
    assert choices['3.2'] == choices['3.4'] == 'configured'

    role = Path(__file__).resolve().parents[3] / 'app/scripts/ansible/roles/haproxy/tasks/check_series_rpm.yml'
    query = yaml.safe_load(role.read_text())[0]['ansible.builtin.command']['argv']
    query = [str(x).replace('{{ ansible_facts.architecture }}', 'x86_64').replace('{{ HAPVER }}', '3.4') for x in query]
    out = subprocess.run(query, env=env, capture_output=True, text=True, check=True).stdout.splitlines()
    assert [line for line in out if line] == ['haproxy-3.4.9-2.fc42.x86_64', 'haproxy-3.4.10-2.fc42.x86_64']


@pytest.mark.parametrize('distribution,target_os', [('Ubuntu', UBUNTU), ('Debian', DEBIAN)])
@pytest.mark.parametrize('valid_checksum', [True, False])
def test_apt_key_staging_verifies_checksum_before_publication(tmp_path, distribution, target_os, valid_checksum):
    """Exercise the role's real key tasks with isolated paths and no network."""
    import json
    import os
    import shutil
    import subprocess
    import sys

    import yaml

    ansible = shutil.which('ansible-playbook')
    if not ansible:
        pytest.skip('Ansible required')
    source_role = (Path(__file__).resolve().parents[3] / 'app/scripts/ansible/roles/haproxy')
    role = tmp_path / 'roles/haproxy'
    (role / 'tasks').mkdir(parents=True)
    (role / 'files').symlink_to(source_role / 'files', target_is_directory=True)
    tasks = yaml.safe_load((source_role / 'tasks/repository_series.yml').read_text())
    selection = next(task for task in tasks if task['name'].startswith('Use only the backend-selected'))
    staging = next(task['block'] for task in tasks if 'block' in task)
    publication = next(i for i, task in enumerate(staging) if task['name'].startswith('Publish the dedicated key'))
    # The first block task creates a staging directory on the system keyring
    # filesystem. Supply our own directory instead and stop before APT tasks.
    (role / 'tasks/main.yml').write_text(yaml.safe_dump([selection, *staging[1:publication + 1]]))
    playbook = tmp_path / 'play.yml'
    playbook.write_text('- hosts: localhost\n  connection: local\n  gather_facts: false\n'
                        '  roles: [haproxy]\n')
    stage = tmp_path / 'staging'
    stage.mkdir()
    target = tmp_path / 'published-key'
    source = optional_source(target_os, '3.4').inventory('3.4')
    if distribution == 'Debian':
        # Exercise get_url with local synthetic bytes and their pinned digest.
        download = tmp_path / 'download.gpg'
        download.write_bytes(b'test download')
        source['key'] = download.as_uri()
        source['sha256'] = hashlib.sha256(download.read_bytes()).hexdigest()
    else:
        # Bundled Ubuntu keys must not use the download URL at all.
        source['key'] = (tmp_path / 'nonexistent-keyserver-response').as_uri()
    if not valid_checksum:
        source['sha256'] = 'a' * 64
    source['path'] = str(target)
    extra = tmp_path / 'vars.json'
    extra.write_text(json.dumps({
        'HAPROXY_SOURCE': source,
        'haproxy_key_stage': {'path': str(stage)},
        'ansible_facts': {'distribution': distribution},
        'ansible_python_interpreter': sys.executable,
    }))
    result = subprocess.run(
        [ansible, '-i', 'localhost,', str(playbook), '-e', '@' + str(extra)],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
        env=dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / 'ansible-local'),
                 ANSIBLE_REMOTE_TEMP=str(tmp_path / 'ansible-remote')),
    )
    if valid_checksum:
        assert result.returncode == 0, result.stdout + result.stderr
        assert hashlib.sha256(target.read_bytes()).hexdigest() == source['sha256']
        assert target.samefile(stage / 'key')
    else:
        assert result.returncode != 0, result.stdout + result.stderr
        diagnostics = result.stdout + result.stderr
        if distribution == 'Ubuntu':
            assert 'HAProxy PPA key checksum mismatch.' in diagnostics
        else:
            assert 'The checksum for' in diagnostics and 'did not match' in diagnostics
        assert not target.exists() and not target.is_symlink()
