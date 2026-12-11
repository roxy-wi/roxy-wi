from unittest.mock import MagicMock, patch

import pytest

from app.modules.server import server


def test_reachable_ssh_port_does_not_require_ping():
    connection = MagicMock()
    with (
        patch.object(server.socket, 'create_connection', return_value=connection) as connect,
        patch.object(server, 'subprocess_execute') as execute,
    ):
        assert server.server_is_up('proxy.example.test', 2222) == 'up'
    connect.assert_called_once_with(('proxy.example.test', 2222), timeout=1)
    connection.__exit__.assert_called_once()
    execute.assert_not_called()


@pytest.mark.parametrize('error', [ConnectionRefusedError, TimeoutError])
def test_unreachable_ssh_port_returns_down(error):
    with patch.object(server.socket, 'create_connection', side_effect=error):
        assert server.server_is_up('2001:db8::1', 2222) == 'down'


def test_virtual_ip_still_uses_ping():
    with (
        patch.object(server, 'subprocess_execute', return_value=(['up'], '')) as execute,
        patch.object(server.socket, 'create_connection') as connect,
    ):
        assert server.server_is_up('192.0.2.10') == 'up'
    execute.assert_called_once()
    assert 'ping -c 1 -W 1 192.0.2.10' in execute.call_args.args[0]
    connect.assert_not_called()
