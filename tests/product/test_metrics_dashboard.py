from datetime import timedelta

import pytest
from bs4 import BeautifulSoup

from app.modules.common.time import utc_now
from app.modules.db import metric
from app.modules.db.db_model import (
    ApacheMetrics,
    Metrics,
    MetricsHttpStatus,
    NginxMetrics,
    Server,
    WafMetrics,
)


def test_haproxy_table_uses_total_connections_for_average_and_peak(product_client, product):
    Server.update(haproxy_metrics=1).where(Server.ip == product.server.ip).execute()
    now = utc_now()
    for age, connections, ssl_endpoints in (
        (timedelta(minutes=5), 10, 4),
        (timedelta(hours=2), 15, 0),
        (timedelta(days=2), 21, 12),
        (timedelta(days=4), 100, 50),
    ):
        Metrics.create(
            serv=product.server.ip, date=now - age, curr_con=connections,
            cur_ssl_con=ssl_endpoints, sess_rate=2, max_sess_rate=3,
        )

    response = product_client.get('/metrics/haproxy/table-metrics')
    assert response.status_code == 200
    table = BeautifulSoup(response.data, 'html.parser')
    row = table.find('span', title=product.server.ip).find_parent('tr')
    # The last six columns are averages followed by peaks, each for 1h, 24h and 3d.
    values = [float(cell.get_text(strip=True)) for cell in row.find_all('td')[-6:]]
    assert values == [10, 12.5, 15.3, 10, 15, 21]


def test_haproxy_table_handles_empty_and_boundary_windows(product, monkeypatch):
    Server.update(haproxy_metrics=1).where(Server.ip == product.server.ip).execute()
    now = utc_now().replace(microsecond=0)
    monkeypatch.setattr(metric, 'utc_now', lambda: now)
    for hours_ago, connections, rate in ((24, 6, 2), (72, 10, 5), (-1, 100, 50)):
        Metrics.create(
            serv=product.server.ip, date=now - timedelta(hours=hours_ago), curr_con=connections,
            cur_ssl_con=0, sess_rate=rate, max_sess_rate=rate,
        )

    row, = metric.select_table_metrics(group_id=1)
    periods = ('1h', '24h', '3d')
    assert [row[f'avg_cur_{period}'] for period in periods] == [0, 6, 8]
    assert [row[f'max_con_{period}'] for period in periods] == [0, 6, 10]
    assert [row[f'avg_sess_{period}'] for period in periods] == [0, 2, 3.5]
    assert [row[f'max_sess_{period}'] for period in periods] == [0, 2, 5]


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


def test_legacy_waf_chart_history_over_long_window(product_client, product, monkeypatch):
    now = utc_now().replace(microsecond=0)
    monkeypatch.setattr(metric, 'utc_now', lambda: now)
    for minutes, connections in ((61, 99), (59, 10), (40, 20), (20, 30), (0, 40)):
        WafMetrics.create(serv=product.server.ip, date=now - timedelta(minutes=minutes), conn=connections)

    response = product_client.post(f'/metrics/waf/{product.server.ip}', data={'time_range': '60'})
    assert response.status_code == 200
    chart = response.json['chartData']
    assert chart['curr_con'] == '10,30,'
    assert len(chart['labels'].rstrip(',').split(',')) == 2
