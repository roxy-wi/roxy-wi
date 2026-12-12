from unittest.mock import Mock

from paramiko import SSHException

from app.modules.server.ssh_connection import SshConnection


def test_automated_command_works_when_server_disallows_pty():
    connection = SshConnection.__new__(SshConnection)
    stdin, stdout, stderr = Mock(), Mock(), Mock()

    def execute(command, *, get_pty, timeout):
        if get_pty:
            raise SSHException('Channel closed.')
        return stdin, stdout, stderr

    connection.ssh = Mock()
    connection.ssh.exec_command.side_effect = execute

    assert connection.run_command('id -u', timeout=7) == (stdin, stdout, stderr)
    connection.ssh.exec_command.assert_called_once_with('id -u', get_pty=False, timeout=7)
    stdout.channel.set_combine_stderr.assert_called_once_with(True)


def test_pty_can_be_requested_explicitly():
    connection = SshConnection.__new__(SshConnection)
    stdin, stdout, stderr = Mock(), Mock(), Mock()
    connection.ssh = Mock()
    connection.ssh.exec_command.return_value = (stdin, stdout, stderr)

    assert connection.run_command('id -u', get_pty=True) == (stdin, stdout, stderr)
    connection.ssh.exec_command.assert_called_once_with('id -u', get_pty=True, timeout=5)
    stdout.channel.set_combine_stderr.assert_not_called()
