from datetime import timedelta

import pytest

from app.modules.common.time import utc_now
from app.modules.db.db_model import ApacheMetrics, Metrics, MetricsHttpStatus, NginxMetrics, Server


def test_snapshot_scopes_and_batches_chart_queries(product_client, product, monkeypatch, service_worker_controls):
    address = product.server.ip
    Server.update(haproxy_metrics=1).execute()
    Server.create(ip='192.0.2.90', hostname='disabled', group_id='1', enabled=0, haproxy=1, haproxy_metrics=1)
    now = utc_now()
    for ip in (address, product.other.ip, '192.0.2.90'):
        Metrics.create(serv=ip, date=now, curr_con=8, cur_ssl_con=4, sess_rate=2, max_sess_rate=10)
        MetricsHttpStatus.create(serv=ip, date=now, ok_ans=1, redir_ans=2, not_found_ans=3, err_ans=4)
    Metrics.create(serv=address, date=now - timedelta(minutes=45), curr_con=9, cur_ssl_con=0,
                   sess_rate=0, max_sess_rate=10)
    calls = []
    execute = product.db.execute_sql

    def track(sql, *args, **kwargs):
        if 'FROM "metrics' in sql:
            calls.append(sql)
        return execute(sql, *args, **kwargs)

    monkeypatch.setattr(product.db, 'execute_sql', track)
    url = '/metrics/haproxy/charts/snapshot'
    response = product_client.post(url, data={'http': 1, 'server_ip': product.other.ip})
    assert response.status_code == 200
    assert set(response.json) == {address}
    assert [row[1:] for row in response.json[address]['main']] == [[8, 4, 2]]
    assert response.json[address]['http'][0][1:] == [1, 2, 3, 4]
    assert len(calls) == 2

    calls.clear()
    data = product_client.post(url, data={'time_range': 60}).json[address]
    assert 'http' not in data
    assert [row[1] for row in data['main']] == [9, 8]
    assert len(calls) == 1
    assert product_client.post(url, data={'time_range': 999}).status_code == 400
    assert product_client.post(url, data={'time_range': 'invalid'}).status_code == 400


@pytest.mark.parametrize('service,model', [('nginx', NginxMetrics), ('apache', ApacheMetrics)])
def test_single_series_dashboard(product_client, product, service, model, service_worker_controls):
    url = f'/metrics/{service}/charts/snapshot'
    assert product_client.post(url).json == {}
    Server.update(**{service: 1, service + '_metrics': 1}).where(Server.ip == product.server.ip).execute()
    model.create(serv=product.server.ip, date=utc_now(), conn=42)
    data = product_client.post(url, data={'http': 1}).json[product.server.ip]
    assert 'http' not in data
    assert data['main'][0][1:] == [42]
