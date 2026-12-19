from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.server import ssh
from app.modules.service.stats import haproxy_stats as stats
from tests.fixtures.haproxy_stats import INFO, FIELDS, ROWS, stats_csv


def test_csv_uses_field_names_and_preserves_unknown_and_empty_fields():
    fields = ['future_counter', *reversed(FIELDS)]
    data = stats.parse_stats(stats_csv([{**ROWS[1], 'pxname': 'quoted,backend',
                                       'future_counter': 'new value', 'last_chk': 'line one\nline two'}], fields))
    assert data[0]['proxy'] == 'quoted,backend'
    assert data[0]['metrics']['future_counter'] == 'new value'
    assert data[0]['metrics']['last_chk'] == 'line one\nline two'
    assert data[0]['metrics']['qcur'] == 0
    assert data[0]['metrics']['econ'] is None
    assert data[0]['kind'] == 'server'
    assert data[0]['metrics']['rtime'] == 10


@pytest.mark.parametrize('status,state', [
    ('UP', 'up'), ('UP 1/3', 'up'), ('DOWN 1/2', 'down'), ('OPEN', 'up'), ('STOP', 'down'),
    ('MAINT (via backend/one)', 'maint'), ('MAINT (resolution)', 'maint'),
    ('DRAIN 1/3', 'drain'), ('NOLB', 'nolb'), ('no check', 'no_check'), ('future state', 'unknown'),
])
def test_runtime_states_keep_full_status(status, state):
    row = stats.parse_stats(stats_csv([{**ROWS[1], 'status': status}]))[0]
    assert row['state'] == state and row['status'] == status


def test_minimal_older_csv_and_empty_proxy_set():
    assert stats.parse_stats('# pxname,svname,type\nproxy,server,2\n')[0]['metrics'].get('req_rate') is None
    assert stats.parse_stats(stats_csv([])) == []


@pytest.mark.parametrize('response', [
    '', 'Permission denied\n', 'Unknown command\n', '# invalid,header\n',
    '# pxname,svname,type\nproxy,one\n', '# pxname,svname,type\nproxy,one,2,unexpected\n',
    '# pxname,svname,type\n,one,2\n', '# pxname,svname,type,type\nproxy,one,2,2\n',
    '# pxname,svname,type\n"unterminated,one,2\n', stats_csv([ROWS[1], ROWS[1]]),
    stats_csv([{**ROWS[1], 'scur': 'not-a-number'}]),
])
def test_invalid_or_truncated_stats_are_not_empty_success(response):
    with pytest.raises(stats.StatsError, match='invalid_response'):
        stats.parse_stats(response)


@pytest.mark.parametrize('response', ['', 'Permission denied', 'Pid: 1\n', INFO + 'Pid: 200\n', INFO.replace('3600', 'bad')])
def test_invalid_info_is_rejected(response):
    with pytest.raises(stats.StatsError, match='invalid_response'):
        stats.parse_info(response)


def test_snapshot_summary_does_not_double_count_proxy_totals(monkeypatch):
    calls = []
    def execute(server, port, command):
        calls.append((server, port, command))
        return stats_csv() if command == 'show stat' else INFO
    monkeypatch.setattr(stats, 'execute_runtime_command', execute)
    data = stats.collect_stats('::1', 1999)
    assert [call[2] for call in calls] == ['show info', 'show stat', 'show info']
    assert data['info']['CurrConns'] == 7
    assert data['summary'] == dict(frontends=1, backends=1, servers=3, down=1, maint=0, drain=0)
    assert data['collected_at'].endswith('Z')
    assert data['rows'][4]['metrics']['hrsp_2xx'] is None


@pytest.fixture
def ssh_node(monkeypatch):
    node = SimpleNamespace(ip='192.0.2.11', server_id=17, settings={'stats_transport': 'ssh'})

    def settings(server_id, service):
        assert (server_id, service) == (17, 'haproxy')
        return [SimpleNamespace(setting=k, value=v) for k, v in node.settings.items()]

    monkeypatch.setattr(stats.service_sql, 'select_service_settings', settings)
    monkeypatch.setattr(stats, 'execute_runtime_command', lambda *args: pytest.fail('Unexpected TCP access'))
    node.connect = MagicMock()
    monkeypatch.setattr(ssh, 'ssh_connect', node.connect)
    node.transport = node.connect.return_value.__enter__.return_value.ssh.get_transport.return_value
    node.channels = [MagicMock() for _ in range(3)]
    node.transport.open_session.side_effect = node.channels
    for channel, response in zip(node.channels, (INFO, stats_csv(), INFO)):
        channel.recv_ready.side_effect = [True, False]
        channel.recv.return_value = response.encode()
        channel.recv_stderr_ready.return_value = False
        channel.exit_status_ready.return_value = True
        channel.recv_exit_status.return_value = 0
    return node


def test_snapshot_reuses_one_authenticated_connection_without_sudo(ssh_node):
    assert stats.collect_overview(ssh_node)['rows']
    ssh_node.connect.assert_called_once_with(ssh_node.ip, connect_timeout=8, banner_timeout=15)
    assert ssh_node.transport.open_session.call_count == 3
    for channel, command in zip(ssh_node.channels, (b'show info\n', b'show stat\n', b'show info\n')):
        channel.exec_command.assert_called_once_with('socat -T 3 stdio UNIX-CONNECT:/run/haproxy/stats-read.sock')
        channel.sendall.assert_called_once_with(command)
        channel.close.assert_called_once()
    ssh_node.connect.return_value.__exit__.assert_called_once()


def test_ssh_reload_rejects_mixed_snapshot(ssh_node):
    ssh_node.channels[2].recv.return_value = INFO.replace('Pid: 100', 'Pid: 101').encode()
    with pytest.raises(stats.StatsError, match='process_changed'):
        stats.collect_overview(ssh_node)
    ssh_node.connect.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize('command', ['show info\nshow stat', 'show stat;clear counters', 'set maxconn global 1'])
def test_ssh_probe_only_allows_snapshot_commands(command):
    run = MagicMock()
    with pytest.raises(stats.StatsError, match='runtime_permissions'):
        stats._ssh_query(run, stats.DEFAULT_STATS_SOCKET, command)
    run.assert_not_called()


@pytest.mark.parametrize('setting,value,code', [
    ('stats_socket', '/run/read.sock,ignoreeof', 'stats_invalid_socket'),
    ('stats_socket', '/run/../read.sock', 'stats_invalid_socket'),
    ('stats_socket', 'relative.sock', 'stats_invalid_socket'),
    ('stats_socket', '/' + 's' * 107, 'stats_invalid_socket'),
    ('dockerized', '1', 'stats_invalid_method'),
    ('stats_transport', 'unknown', 'stats_invalid_method'),
])
def test_invalid_ssh_target_does_not_fall_back_to_tcp(ssh_node, setting, value, code):
    ssh_node.settings[setting] = value
    with pytest.raises(stats.StatsError, match=code):
        stats.collect_overview(ssh_node)
    ssh_node.connect.assert_not_called()


@pytest.mark.parametrize('failure,code,status', [
    ('connect', 'stats_ssh_unavailable', 503), ('socket', 'stats_socket_unavailable', 503),
    ('timeout', 'stats_ssh_timeout', 504), ('limit', 'response_too_large', 502),
])
def test_ssh_failure_does_not_expose_details_or_fall_back(ssh_node, failure, code, status):
    channel = ssh_node.channels[1]
    if failure == 'connect':
        ssh_node.connect.side_effect = OSError('private connection details')
    elif failure == 'socket':
        channel.recv_exit_status.return_value = 1
    elif failure == 'timeout':
        channel.recv.side_effect = TimeoutError('private socket details')
    else:
        channel.recv.return_value = b'x' * (2 * 1024 * 1024 + 1)
    with pytest.raises(stats.StatsError) as caught:
        stats.collect_overview(ssh_node)
    assert str(caught.value) == code and caught.value.status == status
    if failure != 'connect':
        channel.close.assert_called_once()
        ssh_node.connect.return_value.__exit__.assert_called_once()
        ssh_node.channels[2].exec_command.assert_not_called()


@pytest.mark.parametrize('new_info', [INFO.replace('Pid: 100', 'Pid: 101'), INFO.replace('3600', '1')])
def test_reload_during_collection_rejects_mixed_snapshot(monkeypatch, new_info):
    responses = iter([INFO, stats_csv(), new_info])
    monkeypatch.setattr(stats, 'execute_runtime_command', lambda *a: next(responses))
    with pytest.raises(stats.StatsError, match='process_changed'):
        stats.collect_stats('localhost', 1999)


def test_stats_from_different_process_are_rejected(monkeypatch):
    responses = iter([INFO, stats_csv([{**ROWS[1], 'pid': 2}]), INFO])
    monkeypatch.setattr(stats, 'execute_runtime_command', lambda *a: next(responses))
    with pytest.raises(stats.StatsError, match='process_changed'):
        stats.collect_stats('localhost', 1999)


def test_socket_permission_failure_is_distinct_from_malformed_data(monkeypatch):
    monkeypatch.setattr(stats, 'execute_runtime_command', lambda *a: 'Permission denied\n')
    with pytest.raises(stats.StatsError, match='runtime_permissions'):
        stats.collect_stats('localhost', 1999)


@pytest.mark.parametrize('error,code,status', [
    (ConnectionRefusedError('secret'), 'runtime_unavailable', 503),
    (TimeoutError('secret'), 'runtime_timeout', 504),
    (RuntimeError('secret'), 'response_too_large', 502),
])
def test_transport_failure_has_safe_error_code(monkeypatch, error, code, status):
    def execute(*args):
        raise error
    monkeypatch.setattr(stats, 'execute_runtime_command', execute)
    with pytest.raises(stats.StatsError) as caught:
        stats.collect_stats('localhost', 1999)
    assert caught.value.code == code and caught.value.status == status
    assert 'secret' not in str(caught.value)
