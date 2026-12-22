"""Exercise the shared SSH wrapper against a real local Paramiko channel."""
import socket
import threading
from contextlib import nullcontext

import paramiko
import pytest

from app.modules.server import server
from app.modules.server.ssh_connection import SshConnection


class TestServer(paramiko.ServerInterface):
    __test__ = False

    def __init__(self):
        self.pty_requests = 0
        self.commands = []

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == 'session' else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_pty_request(self, channel, *args):
        self.pty_requests += 1
        return False

    def check_channel_exec_request(self, channel, command):
        self.commands.append(command)
        # Send both packets before acknowledging the exec request. The client
        # transport receives both before exec_command() returns.
        channel.sendall_stderr(b'warning\n')
        channel.sendall(b'result')
        channel.send_exit_status(0)
        channel.shutdown_write()
        return True


@pytest.fixture
def local_ssh(monkeypatch):
    client_socket, server_socket = socket.socketpair()
    remote = paramiko.Transport(server_socket)
    client = paramiko.Transport(client_socket)
    implementation = TestServer()
    remote.add_server_key(paramiko.RSAKey.generate(2048))
    ready = threading.Event()
    try:
        remote.start_server(event=ready, server=implementation)
        client.connect(username='test', password='synthetic')
        assert ready.wait(5)
        connection = SshConnection.__new__(SshConnection)
        connection.ssh = paramiko.SSHClient()
        # Socketpair is local to this test; no credentials or remote hosts.
        connection.ssh._transport = client
        monkeypatch.setattr(server.mod_ssh, 'ssh_connect', lambda *args, **kwargs: nullcontext(connection))
        monkeypatch.setattr(server.roxywi_common, 'log_error', lambda *args, **kwargs: None)
        yield implementation
    finally:
        client.close()
        remote.close()
        client_socket.close()
        server_socket.close()


@pytest.mark.parametrize('raw,expected', [(0, 'warning\nresult'), (1, ['warning\n', 'result'])])
def test_command_preserves_receive_order_when_both_packets_are_buffered(local_ssh, raw, expected):
    assert server.ssh_command('192.0.2.11', 'synthetic', raw=raw, timeout=5) == expected
    assert local_ssh.commands == [b'synthetic']
    assert local_ssh.pty_requests == 0


def test_explicit_pty_request_reaches_server_and_denial_surfaces(local_ssh):
    with pytest.raises(Exception, match='Channel closed'):
        server.ssh_command('192.0.2.11', 'synthetic', timeout=5, get_pty=True)
    assert local_ssh.pty_requests == 1
    assert local_ssh.commands == []
