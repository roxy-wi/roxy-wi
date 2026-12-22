from unittest.mock import Mock, call

import pytest
from paramiko import SSHException

from app.modules.server.ssh_connection import SshConnection


def test_automated_command_works_when_server_disallows_pty():
    connection = SshConnection.__new__(SshConnection)
    stdin, stdout, stderr = Mock(), Mock(), Mock()

    connection.ssh = Mock()
    transport = connection.ssh.get_transport.return_value
    channel = transport.open_session.return_value
    channel.makefile_stdin.return_value = stdin
    channel.makefile.return_value = stdout
    channel.makefile_stderr.return_value = stderr
    channel.get_pty.side_effect = SSHException('Channel closed.')

    assert connection.run_command('id -u', timeout=7) == (stdin, stdout, stderr)
    transport.open_session.assert_called_once_with(timeout=7)
    channel.get_pty.assert_not_called()
    connection.ssh.exec_command.assert_not_called()
    assert channel.method_calls[:3] == [
        call.settimeout(7), call.set_combine_stderr(True), call.exec_command('id -u')
    ]


def test_pty_can_be_requested_explicitly():
    connection = SshConnection.__new__(SshConnection)
    stdin, stdout, stderr = Mock(), Mock(), Mock()
    connection.ssh = Mock()
    connection.ssh.exec_command.return_value = (stdin, stdout, stderr)

    assert connection.run_command('id -u', get_pty=True) == (stdin, stdout, stderr)
    connection.ssh.exec_command.assert_called_once_with('id -u', get_pty=True, timeout=5)
    stdout.channel.set_combine_stderr.assert_not_called()


def test_failed_non_pty_exec_closes_channel():
    connection = SshConnection.__new__(SshConnection)
    connection.ssh = Mock()
    channel = connection.ssh.get_transport.return_value.open_session.return_value
    channel.exec_command.side_effect = SSHException('command rejected')

    with pytest.raises(SSHException, match='command rejected'):
        connection.run_command('id -u')

    channel.close.assert_called_once_with()
