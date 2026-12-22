"""Automated SSH responses work with or without terminal line endings."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from paramiko import SSHException

from app.modules.config.path_tokens import encode_file_path
from app.modules.db.db_model import UDPBalancer
from app.modules.server import server
from app.modules.server.ssh_connection import SshConnection


@pytest.fixture(params=['\n', '\r\n'], ids=['LF', 'CRLF'])
def ssh_output(monkeypatch, request, product):
    """Use the real SSH command wrapper and parser, not a live managed host."""
    def configure(lines, command_part):
        connection = SshConnection.__new__(SshConnection)
        connection.ssh = Mock()
        stdin, stdout, stderr = Mock(), Mock(), Mock()
        stdout.read.return_value = (request.param.join(lines) + request.param).encode()
        stderr.readlines.return_value = []

        channel = connection.ssh.get_transport.return_value.open_session.return_value
        channel.get_pty.side_effect = SSHException('PTY denied')
        channel.makefile_stdin.return_value = stdin
        channel.makefile.return_value = stdout
        channel.makefile_stderr.return_value = stderr
        stdout.channel = channel
        channel.recv_exit_status.return_value = 0

        def execute(command):
            assert command_part in command

        channel.exec_command.side_effect = execute

        def connect(ip, **kwargs):
            assert ip == product.server.ip
            return nullcontext(connection)

        monkeypatch.setattr(server.mod_ssh, 'ssh_connect', connect)
        return channel.exec_command

    return configure


def test_nginx_status_preserves_three_fields(product_client, ssh_output):
    execute = ssh_output(['nginx/1.26.3', 'active;1h23min', '3'], 'nginx -v')
    response = product_client.get('/service/nginx/11/status')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert {key: response.json[key] for key in ('Version', 'Uptime', 'Process', 'status')} == {
        'Version': '1.26.3', 'Uptime': '1h23min', 'Process': '3', 'status': 'running',
    }


def test_server_ip_list_returns_individual_addresses(product_client, ssh_output):
    execute = ssh_output(['192.0.2.11', '192.0.2.12'], 'hostname -I')
    response = product_client.get('/server/11/ip')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert response.json == ['192.0.2.11', '192.0.2.12']


@pytest.mark.parametrize('service,section_name', [('nginx', 'server_name'), ('apache', 'ServerName')])
def test_backend_list_preserves_both_file_mappings(product_client, ssh_output, service, section_name):
    first, second = f'/etc/{service}/conf.d/first.conf', f'/etc/{service}/conf.d/second.conf'
    execute = ssh_output([f'{first}: one.example;', f'{second}: two.example;'], section_name)
    response = product_client.get(f'/service/{service}/11/backend')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert response.json['data'] == {encode_file_path(first): 'one.example', encode_file_path(second): 'two.example'}


@pytest.mark.parametrize('status', ['yes', 'no'])
def test_udp_backend_status_is_exact(product_client, product, ssh_output, status):
    listener = UDPBalancer.create(name='DNS', server_id=product.server.server_id,
                                  vip='192.0.2.53', port=53, group_id=1,
                                  config='[]', description='', lb_algo='rr',
                                  check_enabled=1, delay_loop=10, delay_before_retry=10,
                                  retry=3, is_checker=0)
    execute = ssh_output([status], 'keepalived_check.data')
    response = product_client.get(f'/udp/listener/{listener.id}/192.0.2.54')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert response.json['data'] == status


def test_backend_list_skips_blank_lines_and_preserves_colons(product_client, ssh_output):
    first, second = '/etc/nginx/conf.d/first.conf', '/etc/nginx/conf.d/second.conf'
    execute = ssh_output(['', f'{first}: one.example;', '  ', f'{second}: [2001:db8::1];'], 'server_name')
    response = product_client.get('/service/nginx/11/backend')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert response.json['data'] == {encode_file_path(first): 'one.example', encode_file_path(second): '[2001:db8::1]'}


def test_server_ip_list_ignores_blank_lines_and_spaces(product_client, ssh_output):
    execute = ssh_output(['', '  192.0.2.11  2001:db8::11  ', ' '], 'hostname -I')
    response = product_client.get('/server/11/ip')
    execute.assert_called_once()
    assert response.status_code == 200, response.text
    assert response.json == ['192.0.2.11', '2001:db8::11']
