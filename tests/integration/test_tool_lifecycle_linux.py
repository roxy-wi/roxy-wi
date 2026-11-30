"""Opt-in lifecycle checks with a disposable systemd unit or an existing local image."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest


PLAYBOOK = Path(__file__).resolve().parents[2] / 'app/scripts/ansible/roles/roxywi_service.yml'


@pytest.mark.parametrize('runtime', ['native', 'docker', 'podman', 'quadlet'])
def test_existing_worker_lifecycle(tmp_path, runtime):
    if runtime not in os.environ.get('ROXYWI_TEST_TOOL_LIFECYCLE', '').split(','):
        pytest.skip('Select disposable lifecycle targets with ROXYWI_TEST_TOOL_LIFECYCLE')
    assert sys.platform.startswith('linux') and os.geteuid() == 0
    engine = 'podman' if runtime == 'quadlet' else runtime
    component = 'test_' + uuid4().hex.translate(str.maketrans('0123456789', 'ghijklmnop'))
    name = 'roxy-wi-' + component
    unit_name = 'roxywi-' + component + '-container' if runtime == 'quadlet' else name
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp_path / 'local'),
               ANSIBLE_REMOTE_TEMP=str(tmp_path / 'remote'))
    unit_file = None

    def run(*args):
        return subprocess.run(args, capture_output=True, text=True, check=True, timeout=120, env=env).stdout.strip()

    if runtime == 'native':
        # Supply the package record for this temporary unit without modifying the host package database.
        rpm = shutil.which('rpm')
        manager = shutil.which('dpkg-query') or rpm
        stub = tmp_path / Path(manager).name
        version = '1.0' if manager == rpm else 'installed\t1.0'
        stub.write_text(f'#!/bin/sh\nfor last do :; done\nif [ "$last" = "{name}" ]; then\n'
                        f"  printf '%s' '{version}'\nelse\n  exec {manager} \"$@\"\nfi\n")
        stub.chmod(0o755)
        env['PATH'] = str(tmp_path) + os.pathsep + env['PATH']
        unit_file = Path('/run/systemd/system') / (name + '.service')
        definition = '[Service]\nExecStart=/bin/sleep infinity\n'
    else:
        image = os.environ['ROXYWI_TEST_TOOL_IMAGE']
        run(engine, 'image', 'inspect', '--format', '{{.Id}}', image)
        if runtime == 'quadlet':
            unit_file = Path('/etc/containers/systemd') / (unit_name + '.container')
            definition = (f'[Container]\nImage={image}\nContainerName={name}\nNetwork=none\n'
                          'Entrypoint=/bin/sleep\nExec=infinity\n')
        else:
            run(engine, 'create', '--pull=never', '--network=none', '--name', name,
                '--entrypoint=/bin/sleep', image, 'infinity')

    if unit_file:
        with unit_file.open('x') as stream:
            stream.write(definition)
    try:
        if unit_file:
            run('systemctl', 'daemon-reload')
        inventory = tmp_path / 'inventory.json'
        inventory.write_text(json.dumps({'server': {'hosts': {'localhost': {
            'ansible_connection': 'local', 'ansible_python_interpreter': sys.executable, 'PROXY': '',
        }}}}))
        def action(stage, expected_engine=engine, expected_error=None):
            variables = {'roxywi_service_versions': {component: 1}, 'roxywi_install': {
                'component': component, 'engine': expected_engine, 'stage': stage}}
            result = subprocess.run(['ansible-playbook', '-i', str(inventory), str(PLAYBOOK),
                                     '-e', json.dumps(variables)], env=env, text=True,
                                    capture_output=True, timeout=120)
            if expected_error:
                assert result.returncode != 0 and expected_error in result.stdout
            else:
                assert result.returncode == 0, result.stdout + result.stderr

        def pid():
            if unit_file:
                return int(run('systemctl', 'show', unit_name, '--property=MainPID', '--value'))
            return int(run(engine, 'inspect', '--format', '{{.State.Pid}}', name))

        action('start')
        original = pid()
        assert original > 0
        if runtime == 'docker':
            action('stop', expected_engine='native', expected_error='roxywi_error:runtime_changed')
            assert pid() == original
        action('restart')
        restarted = pid()
        assert restarted > 0 and restarted != original
        action('stop')
        assert pid() == 0
        action('start')
        assert pid() > 0
    finally:
        if unit_file:
            try:
                run('systemctl', 'stop', unit_name)
            finally:
                unit_file.unlink()
                run('systemctl', 'daemon-reload')
        else:
            run(engine, 'rm', '-f', name)
