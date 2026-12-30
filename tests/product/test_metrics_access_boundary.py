"""Private regression coverage for metric and overview authorization boundaries."""
import pytest
from app.modules.common.time import utc_now
from app.modules.db.db_model import (
    ApacheMetrics, Metrics, MetricsHttpStatus, NginxMetrics, User, UserGroups, WafMetrics,
)
from app.modules.roxy_wi_tools import Tools


@pytest.fixture
def operator(client, product):
    user = User.create(username='metric-operator', email='metrics@example.test',
                       password=Tools.get_hash('SyntheticMetricPass!'), role_id='3',
                       group_id='1', ldap_user=0, enabled=1)
    UserGroups.create(user_id=user.user_id, user_group_id=1, user_role_id=3)
    response = client.post('/login', json={
        'login': user.username, 'pass': 'SyntheticMetricPass!', 'next': '/admin',
    })
    assert response.status_code == 200
    client.environ_base['HTTP_X_CSRF_TOKEN'] = client.get_cookie('csrf_access_token').value
    client.environ_base['HTTP_ACCEPT'] = 'application/json'
    return client


@pytest.mark.parametrize('service,model', [('haproxy', Metrics), ('nginx', NginxMetrics),
                                           ('apache', ApacheMetrics), ('waf', WafMetrics)])
def test_legacy_history_is_tenant_scoped(operator, product, service, model):
    for server, value in ((product.server, 42), (product.other, 97)):
        kwargs = dict(serv=server.ip, date=utc_now())
        if service == 'haproxy':
            kwargs.update(curr_con=value, cur_ssl_con=0, sess_rate=0, max_sess_rate=0)
        else:
            kwargs.update(conn=value)
        model.create(**kwargs)
    assert operator.post(f'/metrics/{service}/{product.server.ip}').status_code == 200
    denied = operator.post(f'/metrics/{service}/{product.other.ip}')
    assert denied.status_code == 403
    assert product.other.hostname not in denied.text


def test_http_history_is_tenant_scoped(operator, product):
    for server, value in ((product.server, 42), (product.other, 97)):
        MetricsHttpStatus.create(serv=server.ip, date=utc_now(), ok_ans=value,
                                 redir_ans=0, not_found_ans=0, err_ans=0)
    assert operator.post(f'/metrics/haproxy/{product.server.ip}/http').status_code == 200
    assert operator.post(f'/metrics/haproxy/{product.other.ip}/http').status_code == 403


def test_stream_is_tenant_scoped(operator, product):
    MetricsHttpStatus.create(serv=product.other.ip, date=utc_now(), ok_ans=97,
                             redir_ans=0, not_found_ans=0, err_ans=0)
    # Close the streaming response immediately; never run its infinite poll.
    response = operator.get(f'/metrics/haproxy/{product.other.ip}/1/chart-stream', buffered=False)
    try:
        assert response.status_code == 403
    finally:
        response.close()


@pytest.mark.parametrize('kind', ['cpu', 'ram'])
def test_host_metric_authorizes_before_ssh(operator, product, monkeypatch, kind):
    calls = []
    monkeypatch.setattr('app.modules.server.server.ssh_command',
                        lambda target, *_args, **_kw: calls.append(target) or '1 2 3 4 5 6')
    assert operator.post(f'/metrics/{kind}', json={'ip': product.server.ip}).status_code == 200
    assert calls and set(calls) == {product.server.ip}
    calls.clear()
    response = operator.post(f'/metrics/{kind}', json={'ip': product.other.ip})
    assert response.status_code == 403
    assert calls == []


@pytest.mark.parametrize('address,identifier', [('192.0.2.22', 22), ('192.0.2.99', 11), ('192.0.2.11', 22)])
def test_overview_authorizes_before_runtime_connection(operator, product, monkeypatch, address, identifier):
    calls = []
    monkeypatch.setattr('app.routes.service.routes.execute_runtime_command',
                        lambda target, *_args, **_kw: calls.append(target) or 'Maxconn: 42')
    control = operator.get(f'/service/cpu-ram-metrics/{product.server.ip}/{product.server.server_id}/local/haproxy')
    assert control.status_code == 200
    assert calls == [product.server.ip]
    calls.clear()
    denied = operator.get(f'/service/cpu-ram-metrics/{address}/{identifier}/synthetic/haproxy')
    assert denied.status_code == 403
    assert calls == []


def test_stream_stops_after_target_group_changes(operator, product, monkeypatch):
    from app.modules.db.db_model import Server
    from app.modules.db import metric as metric_sql
    calls = []
    original = metric_sql.select_metrics
    def track(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(metric_sql, 'select_metrics', track)
    monkeypatch.setattr('app.routes.metric.routes.time.sleep', lambda _seconds: None)
    Metrics.create(serv=product.server.ip, date=utc_now(), curr_con=42,
                   cur_ssl_con=0, sess_rate=0, max_sess_rate=0)
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        iterator = iter(response.response)
        assert b'42' in next(iterator)
        assert calls == [product.server.ip]
        Server.update(group_id='2').where(Server.server_id == product.server.server_id).execute()
        assert next(iterator, None) is None
        assert calls == [product.server.ip]
    finally:
        response.close()


def test_metric_service_permission_and_local_controller(operator, product, monkeypatch):
    user = User.get(User.username == 'metric-operator')
    User.update(user_services='2').where(User.user_id == user.user_id).execute()
    response = operator.post(f'/metrics/haproxy/{product.server.ip}')
    assert response.status_code == 403
    assert operator.post(f'/metrics/haproxy/{product.server.ip}/http').status_code == 403
    response = operator.get(f'/service/cpu-ram-metrics/{product.server.ip}/{product.server.server_id}/local/haproxy')
    assert response.status_code == 403
    monkeypatch.setattr('app.modules.roxywi.metrics.show_cpu_metrics',
                        lambda target: {'chartData': {'cpus': target}})
    assert operator.post('/metrics/cpu', json={'ip': '127.0.0.1'}).json['chartData']['cpus'] == '127.0.0.1'

@pytest.mark.parametrize('stored,requested', [
    ('2001:0db8:0:1::2', '2001:0db8:0:1::2'),
    ('2001:0db8:0:1::2', '2001:db8:0:1::2'),
    ('2001:db8:0:1::2', '2001:0db8:0:1::2'),
])
def test_ipv6_metrics_use_registered_identity(operator, product, monkeypatch, stored, requested):
    from app.modules.db.db_model import Server
    Server.update(ip=stored).where(Server.server_id == product.server.server_id).execute()
    Metrics.create(serv=stored, date=utc_now(), curr_con=42, cur_ssl_con=0, sess_rate=0, max_sess_rate=0)
    MetricsHttpStatus.create(serv=stored, date=utc_now(), ok_ans=42, redir_ans=0, not_found_ans=0, err_ans=0)
    calls = []
    monkeypatch.setattr('app.modules.server.server.ssh_command',
                        lambda target, *_args, **_kw: calls.append(target) or '1 2 3 4 5 6')
    monkeypatch.setattr('app.routes.service.routes.execute_runtime_command',
                        lambda target, *_args, **_kw: calls.append(target) or 'Maxconn: 42')
    for kind in ('cpu', 'ram'):
        assert operator.post(f'/metrics/{kind}', json={'ip': requested}).status_code == 200
    assert operator.get(f'/service/cpu-ram-metrics/{requested}/{product.server.server_id}/local/haproxy').status_code == 200
    assert calls and set(calls) == {stored}
    for path, key in [('', 'curr_con'), ('/http', 'http_2xx')]:
        chart = operator.post(f'/metrics/haproxy/{requested}{path}')
        assert chart.status_code == 200
        assert '42' in str(chart.json['chartData'][key])
        assert stored in chart.json['chartData']['server']
    response = operator.get(f'/metrics/haproxy/{requested}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        assert b'42' in next(iter(response.response))
    finally:
        response.close()


def test_stream_does_not_reload_inventory(operator, product, monkeypatch):
    from app.modules.roxywi import common
    monkeypatch.setattr('app.routes.metric.routes.time.sleep', lambda _seconds: None)
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        iterator = iter(response.response)
        assert next(iterator).startswith(b'data:')
        def unexpected(*args, **kwargs):
            pytest.fail('stream reloaded UI inventory')
        monkeypatch.setattr(common, 'get_users_params', unexpected)
        monkeypatch.setattr(common, 'get_dick_permit', unexpected)
        assert next(iterator).startswith(b'data:')
    finally:
        response.close()


def test_metric_lookup_failure_is_server_error(operator, product, monkeypatch):
    from app.modules.db import server as server_sql
    def failure(*args, **kwargs):
        raise RuntimeError('synthetic-secret-database-error')
    monkeypatch.setattr(server_sql, 'get_server_by_ip', failure)
    response = operator.post(f'/metrics/haproxy/{product.server.ip}')
    assert response.status_code == 500
    assert 'synthetic-secret' not in response.text


def test_stream_lookup_failure_logs_and_stops(operator, product, monkeypatch):
    from app.modules.db import server as server_sql, metric as metric_sql
    from app.modules.roxywi import logger
    calls, logged = [], []
    original = metric_sql.select_metrics
    def track(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(metric_sql, 'select_metrics', track)
    monkeypatch.setattr('app.routes.metric.routes.time.sleep', lambda _seconds: None)
    monkeypatch.setattr(logger, 'error', lambda *args, **kwargs: logged.append((args, kwargs)))
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        iterator = iter(response.response)
        assert next(iterator).startswith(b'data:')
        def failure(*args, **kwargs):
            raise RuntimeError('synthetic-secret-database-error')
        monkeypatch.setattr(server_sql, 'get_server_by_ip', failure)
        monkeypatch.setattr(server_sql, 'get_server', failure)
        assert next(iterator, None) is None
        assert calls == [product.server.ip]
        assert logged and 'synthetic-secret' not in repr(logged)
    finally:
        response.close()

@pytest.mark.parametrize('address', ['2001:0db8:0:1::2', '::ffff:192.0.2.11'])
def test_ipv6_metric_alias_does_not_cross_identity(operator, product, monkeypatch, address):
    from app.modules.db.db_model import Server
    Server.update(ip='2001:db8:0:1::2').where(Server.server_id == product.other.server_id).execute()
    calls = []
    monkeypatch.setattr('app.modules.server.server.ssh_command', lambda *args: calls.append(args))
    assert operator.post('/metrics/cpu', json={'ip': address}).status_code == 403
    assert calls == []


def test_ipv6_alias_ambiguity_fails_closed(operator, product):
    from app.modules.db.db_model import Server
    Server.update(ip='2001:0db8:0:1::2').where(Server.server_id == product.server.server_id).execute()
    Server.update(ip='2001:db8:0:1::2').where(Server.server_id == product.other.server_id).execute()
    assert operator.post('/metrics/haproxy/2001:0db8:0000:1::2').status_code == 403
    assert operator.post('/metrics/haproxy/2001:db8:0:1::2').status_code == 403
    assert operator.post('/metrics/haproxy/2001:0db8:0:1::2').status_code == 200


@pytest.mark.parametrize('change', ['permission', 'membership', 'active_group', 'disabled', 'address', 'revoked'])
def test_stream_stops_on_live_authorization_changes(operator, product, monkeypatch, change):
    from app.modules.db.db_model import Server
    from app.modules.db import metric as metric_sql
    monkeypatch.setattr('app.routes.metric.routes.time.sleep', lambda _seconds: None)
    calls = []
    original = metric_sql.select_metrics
    def track(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(metric_sql, 'select_metrics', track)
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        iterator = iter(response.response)
        assert next(iterator).startswith(b'data:')
        user = User.get(User.username == 'metric-operator')
        if change == 'permission':
            User.update(user_services='2').where(User.user_id == user.user_id).execute()
        elif change == 'membership':
            UserGroups.delete().where(UserGroups.user_id == user.user_id).execute()
        elif change == 'active_group':
            User.update(group_id='2').where(User.user_id == user.user_id).execute()
        elif change == 'disabled':
            User.update(enabled=0).where(User.user_id == user.user_id).execute()
        elif change == 'revoked':
            from flask_jwt_extended import decode_token
            from app.modules.db.token import revoke_token
            claims = decode_token(operator.get_cookie('access_token_cookie').value)
            revoke_token(claims['jti'], claims['exp'])
        else:
            Server.update(ip='192.0.2.99').where(Server.server_id == product.server.server_id).execute()
        assert next(iterator, None) is None
        assert calls == [product.server.ip]
    finally:
        response.close()


def test_stream_initial_collection_failure_returns_generic_500(operator, product, monkeypatch):
    from app.modules.db import metric as metric_sql
    from app.modules.roxywi import logger
    logged = []
    def fail(*args, **kwargs):
        raise RuntimeError('synthetic-secret-database-error')
    monkeypatch.setattr(metric_sql, 'select_metrics', fail)
    monkeypatch.setattr(logger, 'error', lambda *args, **kwargs: logged.append((args, kwargs)))
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream')
    assert response.status_code == 500
    assert 'synthetic-secret' not in response.text
    assert logged and 'synthetic-secret' not in repr(logged)


def test_stream_select_count_is_independent_of_inventory(operator, product, monkeypatch):
    from app.modules.db.db_model import Server
    monkeypatch.setattr('app.routes.metric.routes.time.sleep', lambda _seconds: None)
    queries = []
    original = product.db.execute_sql
    def track(sql, *args, **kwargs):
        if sql.lstrip().upper().startswith('SELECT'):
            queries.append(sql)
        return original(sql, *args, **kwargs)
    monkeypatch.setattr(product.db, 'execute_sql', track)
    response = operator.get(f'/metrics/haproxy/{product.server.ip}/0/chart-stream', buffered=False)
    try:
        assert response.status_code == 200
        iterator = iter(response.response)
        assert next(iterator).startswith(b'data:')
        queries.clear()
        assert next(iterator).startswith(b'data:')
        first = len(queries)
        for i in range(100):
            Server.create(ip=f'198.51.100.{i+1}', hostname=f'synthetic-{i}', group_id='1', enabled=1, haproxy=1)
        queries.clear()
        assert next(iterator).startswith(b'data:')
        assert len(queries) == first
        assert 0 < first < 20
    finally:
        response.close()
