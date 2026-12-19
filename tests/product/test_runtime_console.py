import json

import pytest

from app.modules.db.db_model import ActionHistory, ServiceSetting, User, UserGroups
from app.modules.service import runtime_console as console
from tests.fixtures.haproxy_stats import stats_csv


STATE = '1\n# be_name srv_name srv_addr srv_op_state\nweb one 192.0.2.30 2\n'
HELP = ('The following commands are valid at this level:\n'
        '  show servers state [<backend>] : dump server states\n'
        '  set server <backend>/<server> : change a server\n')


@pytest.fixture
def runtime_host(monkeypatch, product):
    calls = []
    replies = {'help': HELP, 'show stat': stats_csv(), 'show servers state': STATE}

    def run(remote, argv, *, data, timeout, sudo):
        assert sudo is True
        assert remote.server.server_id == product.server.server_id
        calls.append((argv, data))
        assert argv[:2] == ['socat', 'stdio']
        prefix, separator, command = data.rstrip('\n').partition(';')
        assert separator and prefix == 'set severity-output number'
        reply = replies[command]
        if isinstance(reply, Exception):
            raise reply
        return '\n' + reply

    monkeypatch.setattr(console.Remote, 'run', run)
    return replies, calls


def action(client, product, **body):
    return client.post(f'/runtimeapi/action/{product.server.ip}', json=body)


def test_suggestions_use_socket_syntax_and_live_names(product_client, product, runtime_host):
    url = f'/runtimeapi/suggestions/{product.server.ip}'
    assert product_client.get(url + '?kind=commands').json['suggestions'] == [
        {'value': 'show servers state', 'label': 'show servers state [<backend>]'},
        {'value': 'set server', 'label': 'set server <backend>/<server>'},
    ]
    assert product_client.get(url + '?kind=objects').json['suggestions'] == {
        'backend': ['web'], 'frontend': ['public'], 'server': ['database/primary', 'web/one', 'web/two'],
    }
    assert [data.split(';')[1] for _, data in runtime_host[1]] == ['help\n', 'show stat\n']


@pytest.mark.parametrize('command', ['', '  ', 'show info\n', 'show info;show stat', 'set ssl cert site <<',
                                     'a' * 4097, None, ['show info']])
def test_invalid_commands_do_not_reach_a_socket(product_client, product, runtime_host, command):
    response = action(product_client, product, command=command)
    assert response.status_code == 400
    assert response.json['code'] == 'invalid_command'
    assert not runtime_host[1]


@pytest.mark.parametrize('command,reply,expected,status', [
    ('show info', TimeoutError('private detail'), 'timeout', 504),
    ('show info', ConnectionRefusedError('private detail'), 'unavailable', 502),
    ('show info', RuntimeError('Remote output exceeded the size limit'), 'too_large', 502),
    ('set weight web/one 20', ConnectionResetError('private detail'), 'unknown_result', 502),
    ('set weight web/one 20', 'Permission denied\n', 'denied', 403),
    ('show xyz', 'Unknown command. Please enter one of the following commands only :\n  help ...', 'rejected', 422),
    ('set server web/missing state ready', 'No such server.\n', 'rejected', 422),
    ('set maxconn global 99999999', '[3]: Value out of range.\n', 'rejected', 422),
    ('disable frontend public', '[3]: Permission denied\n', 'denied', 403),
])
def test_console_errors_do_not_report_success_or_retry(product_client, product, runtime_host, command, reply, expected, status):
    replies, calls = runtime_host
    replies[command] = reply
    response = action(product_client, product, command=command)
    assert response.status_code == status and response.json['code'] == expected
    assert 'private detail' not in response.text
    assert [data for _, data in calls] == ['set severity-output number;' + command + '\n']


def test_results_keep_raw_output_and_bound_table_preview(product_client, product, runtime_host):
    replies, _ = runtime_host
    replies['show info'] = 'Version: 3.2\nAddress: [::1]:1999\n'
    response = action(product_client, product, command='show info')
    assert response.json['table']['rows'] == [['Version', '3.2'], ['Address', '[::1]:1999']]
    replies['show servers state web'] = STATE + 'web more 192.0.2.31 2\n' * 200
    response = action(product_client, product, command='show servers state web')
    assert len(response.json['table']['rows']) == 200 and response.json['table']['total'] == 201
    assert response.json['output'] == replies['show servers state web']
    response = action(product_client, product, command='show stat')
    assert response.json['table']['columns'][0] == 'pxname'


def test_obsolete_save_requests_do_not_execute_a_command(product_client, product, runtime_host):
    url = f'/runtimeapi/action/{product.server.ip}'
    assert product_client.post(url, json={'command': 'disable frontend public', 'save': True}).status_code == 400
    assert product_client.post(url, data={'servaction': 'disable', 'servbackend': 'frontend public',
                                          'save': 'on'}).status_code == 400
    assert not runtime_host[1]
    reply = product_client.post(url, json={'command': 'show servers state', 'save': False})
    assert reply.status_code == 200 and reply.json['output'] == STATE
    assert len(runtime_host[1]) == 1


def test_mutation_runs_once_and_audits_without_values(product_client, product, runtime_host):
    replies, calls = runtime_host
    command = 'set map #1 token private-value'
    replies[command] = ''
    response = action(product_client, product, command=command)
    assert response.json == {'output': '', 'table': None}
    assert [data for _, data in calls] == ['set severity-output number;' + command + '\n']
    assert ActionHistory.get(ActionHistory.action.startswith('Runtime API:')).action == 'Runtime API: set map'


@pytest.mark.parametrize('engine', ['docker', 'podman'])
def test_container_console_and_hints_use_selected_namespace(product_client, product, monkeypatch, engine):
    for key, value in {'dockerized': '1', 'container_engine': engine, 'container_name': 'proxy-test'}.items():
        ServiceSetting.create(server_id=product.server.server_id, service='haproxy', setting=key, value=value)
    calls = []

    def run(remote, argv, *, data, timeout):
        envelope = json.loads(data)
        assert envelope['runtime']['engine'] == engine and envelope['name'] == 'proxy-test'
        assert remote.server.server_id == product.server.server_id
        prefix, command = envelope['payload']['command'].split(';')
        assert prefix == 'set severity-output number'
        calls.append(command)
        return HELP if command == 'help' else STATE
    monkeypatch.setattr(console.managed_runtime.Remote, 'run', run)
    assert product_client.get(f'/runtimeapi/suggestions/{product.server.ip}?kind=commands').status_code == 200
    assert action(product_client, product, command='show servers state').json['table']['rows'][0][1] == 'one'
    assert calls == ['help', 'show servers state']


def test_permissions_apply_to_commands_and_completion(product_client, product, runtime_host):
    def check(address):
        assert product_client.post(f'/runtimeapi/action/{address}', json={'command': 'show info'}).status_code == 403
        assert product_client.post(f'/runtimeapi/action/{address}', json={'command': 'set server web/one state maint'}).status_code == 403
        assert product_client.post(f'/runtimeapi/action/{address}', data={
            'servaction': 'disable', 'servbackend': 'server web/one', 'save': 'on',
        }).status_code == 403
        assert product_client.get(f'/runtimeapi/suggestions/{address}?kind=commands').status_code == 403
    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    check(product.other.ip)
    UserGroups.update(user_role_id=4).where(UserGroups.user_id == product.admin.user_id).execute()
    assert product_client.get('/runtimeapi').status_code == 403
    check(product.server.ip)
    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    User.update(user_services='2 3').where(User.user_id == product.admin.user_id).execute()
    check(product.server.ip)
    assert not runtime_host[1]
