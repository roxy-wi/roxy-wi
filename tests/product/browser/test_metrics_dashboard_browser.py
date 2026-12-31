"""Exercise the group dashboard and server charts with real Chart.js."""
import os
from datetime import timedelta

import pytest

from app.modules.common.time import utc_now
from app.modules.db.db_model import ApacheMetrics, Metrics, MetricsHttpStatus, NginxMetrics, Server, Waf, WafMetrics


pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1',
)]


@pytest.fixture
def service_charts(logged_in, last_config_edit, monkeypatch):
    page = logged_in
    monkeypatch.setattr('app.routes.service.routes.server_mod.subprocess_execute', lambda command: (['0'], ''))
    page.route('**/service/*/statuses', lambda route: route.fulfill(json={'data': []}))
    page.route('**/service/*/*/backend', lambda route: route.fulfill(json={'data': ''}))
    page.route('**/service/*/bytes/*', lambda route: route.fulfill(body=''))
    page.route('**/service/nginx/connections/*', lambda route: route.fulfill(body=''))
    page.route('**/service/cpu-ram-metrics/**', lambda route: route.fulfill(body=''))
    # Track live subscriptions without keeping the test server's SSE handlers running.
    page.add_init_script("""
        window.metricStreams = new Set();
        window.EventSource = class {
            constructor(url) { if (url.endsWith('/chart-stream')) metricStreams.add(this); }
            close() { metricStreams.delete(this); }
        };
    """)
    return page


@pytest.mark.parametrize('waf_metrics', [None, 0, 1], ids=['no-waf', 'disabled', 'enabled'])
def test_haproxy_service_loads_only_visible_charts(service_charts, product_url, product, waf_metrics):
    page = service_charts
    server = product.server
    server.haproxy_metrics = 1
    server.save()
    if waf_metrics is not None:
        Waf.create(server_id=server.server_id, metrics=waf_metrics)
    now = utc_now().replace(microsecond=0)
    for minutes, connections in [(50, 7), (40, 8), (1, 9)]:
        WafMetrics.create(serv=server.ip, date=now - timedelta(minutes=minutes), conn=connections)

    waf_url = f'{product_url}/metrics/waf/{server.ip}'
    requests = []
    page.on('request', lambda req: requests.append(req.post_data) if req.url == waf_url else None)
    assert page.goto(f'{product_url}/service/haproxy/{server.ip}').status == 200
    page.wait_for_function('$.active === 0')
    canvas = page.locator('#waf_metrics_div canvas')
    assert canvas.count() == int(bool(waf_metrics))
    assert requests == (['time_range=30'] if waf_metrics else [])
    if waf_metrics:
        assert canvas.evaluate('el => Chart.getChart(el).data.datasets[0].data.map(Number)') == [9]

    page.evaluate("$('#time-range').val('60').trigger('selectmenuchange')")
    page.wait_for_function('$.active === 0')
    assert requests == (['time_range=30', 'time_range=60'] if waf_metrics else [])
    if waf_metrics:
        assert canvas.evaluate('el => Chart.getChart(el).data.datasets[0].data.map(Number)') == [7, 9]
    for chart in (server.ip, 'http_' + server.ip):
        assert page.evaluate('id => !!Chart.getChart(id)', chart)
    assert page.evaluate('metricStreams.size') == 2


def test_late_waf_metrics_cannot_replace_the_latest_chart(service_charts, product_url, product):
    page = service_charts
    server = product.server
    server.haproxy_metrics = 1
    server.save()
    Waf.create(server_id=server.server_id, metrics=1)
    page.goto(f'{product_url}/service/haproxy/{server.ip}')
    page.wait_for_function("Chart.getChart('waf_' + server_ip) && $.active === 0")
    result = page.evaluate("""() => {
        const original = $.ajax;
        const pending = [];
        $.ajax = options => pending.push(options);
        const reply = value => ({chartData: {curr_con: value + ',', labels: '12:00,', server: server_ip}});
        try {
            removeData();
            getWafChartData(server_ip);
            getWafChartData(server_ip);
            pending[1].success(reply(9));
            pending[0].success(reply(3));
            const canvas = document.getElementById('waf_' + server_ip);
            const points = Chart.getChart(canvas).data.datasets[0].data.map(Number);
            removeData();
            getWafChartData(server_ip);
            const replacement = canvas.cloneNode();
            canvas.replaceWith(replacement);
            pending[2].success(reply(7));
            return {points, replacementHasChart: !!Chart.getChart(replacement)};
        } finally { $.ajax = original; }
    }""")
    assert result == {'points': [9], 'replacementHasChart': False}


@pytest.mark.parametrize('service,model', [('nginx', NginxMetrics), ('apache', ApacheMetrics)])
def test_single_series_service_chart_keeps_its_last_sample(service_charts, product_url, product, service, model):
    page = service_charts
    server = product.server
    Server.update(**{service: 1, service + '_metrics': 1}).where(Server.server_id == server.server_id).execute()
    model.create(serv=server.ip, date=utc_now(), conn=0)
    assert page.goto(f'{product_url}/service/{service}/{server.ip}').status == 200
    page.wait_for_function('$.active === 0')
    canvas = page.locator(f'canvas[id="{service}_{server.ip}"]')
    assert canvas.evaluate('el => Chart.getChart(el).data.datasets[0].data.map(Number)') == [0]
    assert page.evaluate('metricStreams.size') == 1


def test_dashboard_batches_charts_and_pauses_in_background(logged_in, product_url, service_worker_controls):
    page = logged_in
    now = utc_now()
    for index in range(1, 21):
        ip = f'198.51.100.{index}'
        Server.create(hostname=f'node-{index}', ip=ip, group_id='1', cred_id=11, haproxy=1, haproxy_metrics=1)
        Metrics.create(serv=ip, date=now, curr_con=index, cur_ssl_con=4, sess_rate=2, max_sess_rate=10)
        MetricsHttpStatus.create(serv=ip, date=now, ok_ans=1, redir_ans=2, not_found_ans=3, err_ans=index)
    base = product_url + '/metrics/haproxy'
    snapshot = base + '/charts/snapshot'
    requests = []
    page.on('request', lambda req: requests.append(req.url) if req.url.startswith(base + '/') else None)
    page.clock.install()
    assert page.goto(base).status == 200
    page.wait_for_function('Object.keys(Chart.instances).length === 40')
    assert requests == [snapshot]
    assert page.evaluate("Chart.getChart('http_198.51.100.20').data.datasets[3].data") == [20]
    ids = page.evaluate('Object.keys(Chart.instances)')
    with page.expect_response(snapshot):
        page.clock.fast_forward(61000)
    page.wait_for_function('$.active === 0')
    assert page.evaluate('Object.keys(Chart.instances)') == ids
    assert requests == [snapshot] * 2

    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable: true, value: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.clock.fast_forward(120000)
    assert requests == [snapshot] * 2
    with page.expect_response(snapshot):
        page.evaluate("""() => {
            delete document.hidden;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
    page.wait_for_function('$.active === 0')
    assert requests == [snapshot] * 3

    with page.expect_response(snapshot):
        page.evaluate("$('#hide_http_metrics').prop('checked', true).trigger('change')")
    page.wait_for_function('Object.keys(Chart.instances).length === 20')
    assert requests == [snapshot] * 4
    with page.expect_response(snapshot) as result:
        page.evaluate("$('#time-range').val('720').trigger('selectmenuchange')")
    assert 'time_range=720' in result.value.request.post_data
    assert 'http=0' in result.value.request.post_data
    assert requests == [snapshot] * 5


def test_dashboard_coalesces_pending_changes_and_retries(logged_in, product_url, product, service_worker_controls):
    page = logged_in
    product.server.haproxy_metrics = 1
    product.server.save()
    page.clock.install()
    page.goto(product_url + '/metrics/haproxy')
    page.wait_for_function('Object.keys(Chart.instances).length === 2 && $.active === 0')
    page.evaluate("""() => {
        const original = $.ajax;
        window.pendingCharts = [];
        $.ajax = options => {
            if (!options.url.endsWith('/charts/snapshot')) return original(options);
            const deferred = $.Deferred();
            pendingCharts.push({deferred, range: options.data.time_range});
            return deferred;
        };
        for (const range of ['60', '180', '720']) {
            $('#time-range').val(range).trigger('selectmenuchange');
        }
    }""")
    assert page.evaluate('pendingCharts.map(p => p.range)') == ['60']
    page.evaluate('() => { pendingCharts[0].deferred.resolve({}); }')
    page.wait_for_function('pendingCharts.length === 2')
    assert page.evaluate('pendingCharts[1].range') == '720'
    # Both a superseded response and a failed request preserve the last charts.
    page.evaluate('() => { pendingCharts[1].deferred.reject(); }')
    assert page.evaluate('Object.keys(Chart.instances).length') == 2
    page.clock.fast_forward(61000)
    assert page.evaluate('pendingCharts.length') == 3
    page.evaluate('() => { pendingCharts[2].deferred.resolve({}); }')
    assert page.evaluate('Object.keys(Chart.instances).length') == 0
