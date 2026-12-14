"""Native HAProxy socket routing, authorization and failure semantics."""
import pytest

from app.modules.db.db_model import ServiceSetting
from app.modules.service import managed_runtime, native_runtime


def settings(**overrides):
    values = dict(serverSettingsSave='11', serverSettingsDockerized='0', serverSettingsRestart='0',
                  runtime_transport='ssh', runtime_read_socket='/run/haproxy/read.sock',
                  runtime_admin_socket='/run/haproxy/admin.sock', runtime_read_cred='')
    return {**values, **overrides}


def test_settings_round_trip(product_client, product):
    assert native_runtime.sockets(11) is None
    assert product_client.post('/service/settings/haproxy', data=settings()).status_code == 200
    view = product_client.get('/service/settings/haproxy/11')
    assert 'value="ssh" selected' in view.text and '/run/haproxy/read.sock' in view.text
    assert native_runtime.sockets(11).admin == '/run/haproxy/admin.sock'
    assert native_runtime.sockets(22) is None
    assert product_client.post('/service/settings/haproxy', data=settings(runtime_transport='tcp')).status_code == 200
    assert native_runtime.sockets(11) is None


@pytest.mark.parametrize('bad', [
    dict(runtime_transport='auto'), dict(runtime_read_socket='/tmp/test.sock'),
    dict(runtime_admin_socket='/var/run/haproxy/read.sock'), dict(runtime_admin_socket='/run/haproxy/../docker.sock'),
    dict(runtime_read_socket='/run/haproxy.sock,foo'), dict(serverSettingsDockerized='1'),
    dict(runtime_read_cred='-1'), dict(runtime_read_cred='9999999'),
])
def test_bad_settings_are_atomic(product_client, product, bad):
    assert product_client.post('/service/settings/haproxy', data=settings(**bad)).status_code == 400
    assert native_runtime.sockets(11) is None


def test_runtime_validation_does_not_expose_exception_details(product_client, product, monkeypatch):
    def invalid(_values):
        raise ValueError('private validation detail')

    monkeypatch.setattr(native_runtime, 'validate', invalid)
    response = product_client.post('/service/settings/haproxy', data=settings())
    assert response.status_code == 400
    assert response.json == {'error': 'Invalid HAProxy Runtime API settings'}
    assert not ServiceSetting.select().where(ServiceSetting.server_id == product.server.server_id).exists()


@pytest.fixture
def ssh_node(product, monkeypatch):
    for key, value in [('runtime_transport', 'ssh'), ('runtime_read_cred', '15')]:
        ServiceSetting.create(server_id=11, service='haproxy', setting=key, value=value)
    monkeypatch.setattr(managed_runtime.haproxy_runtime, 'execute_runtime_command',
                        lambda *a, **kw: pytest.fail('Unexpected TCP request'))
    return product.server.ip


@pytest.mark.parametrize('command,read', [
    ('show info', True), ('show stat', True), ('show sess', False), ('show table', False),
    ('set server test/one state drain', False), ('set server test/one weight 10', False),
    ('set maxconn global 1000', False), ('show acl', False),
])
def test_separate_commands_and_credentials(ssh_node, monkeypatch, command, read):
    calls = []
    def run(self, args, **options):
        calls.append((args, options))
        return '\n'
    monkeypatch.setattr(native_runtime.Remote, 'run', run)
    assert managed_runtime.execute_runtime_command(ssh_node, 1999, command) == '\n'
    path = native_runtime.READ_SOCKET if read else native_runtime.ADMIN_SOCKET
    assert calls == [(['socat', 'stdio', 'UNIX-CONNECT:' + path],
                      dict(data=command + '\n', timeout=5, sudo=not read, cred_id=15 if read else None))]


@pytest.mark.parametrize('response', ['', 'failure', 'timeout'])
def test_no_fallback_or_replay(ssh_node, monkeypatch, response):
    calls = []
    def run(self, args, **options):
        calls.append(options)
        if response == 'failure':
            raise native_runtime.RemoteError('failed')
        if response == 'timeout':
            raise TimeoutError
        return response
    monkeypatch.setattr(native_runtime.Remote, 'run', run)
    with pytest.raises(OSError):
        managed_runtime.execute_runtime_command(ssh_node, 1999, 'set server a/b state maint')
    assert len(calls) == 1


@pytest.mark.parametrize('line', ['show info\nshow stat', 'show stat;show info', 'show stat\0', 'show stat <<'])
def test_reject_batches_before_ssh(ssh_node, monkeypatch, line):
    monkeypatch.setattr(native_runtime.Remote, 'run', lambda *a, **kw: pytest.fail('SSH used'))
    with pytest.raises(ValueError):
        managed_runtime.execute_runtime_command(ssh_node, 1999, line)


def test_reject_other_group_monitor_account_and_non_admin(product_client, product):
    from app.modules.db.db_model import Cred, UserGroups
    account = Cred.create(name='other-monitor', username='monitor', group_id=2, shared=0)
    response = product_client.post('/service/settings/haproxy', data=settings(runtime_read_cred=str(account.id)))
    assert response.status_code == 400
    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    assert product_client.post('/service/settings/haproxy', data=settings()).status_code == 403
    assert native_runtime.sockets(11) is None


def test_native_console_uses_selected_admin_path(product, monkeypatch, ssh_node):
    from app.modules.service.runtime_console import Console
    ServiceSetting.create(server_id=11, service='haproxy', setting='runtime_admin_socket', value='/run/haproxy/admin.sock')
    def send(self, args, **options):
        assert args == ['socat', 'stdio', 'UNIX-CONNECT:/run/haproxy/admin.sock']
        assert options['data'] == 'set severity-output number;show cli level\n'
        return '\nadmin\n'
    monkeypatch.setattr(native_runtime.Remote, 'run', send)
    assert Console(ssh_node).send('show cli level') == 'admin\n'


def test_local_helper_can_use_unix_socket(monkeypatch):
    from unittest.mock import MagicMock
    import socket
    from app.modules.service import haproxy_runtime
    if not hasattr(socket, 'AF_UNIX'):
        pytest.skip('Unix sockets unavailable')
    factory = MagicMock()
    connection = factory.return_value.__enter__.return_value
    connection.recv.side_effect = [b'list\n', b'']
    monkeypatch.setattr(socket, 'socket', factory)
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **kw: pytest.fail('Unexpected TCP'))
    path = '/run/haproxy/admin.sock'
    assert haproxy_runtime.execute_runtime_command(
        'localhost', 1999, 'show acl', unix_socket=path) == 'list\n'
    factory.assert_called_once_with(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.connect.assert_called_once_with(path)
    connection.sendall.assert_called_once_with(b'show acl\n')
