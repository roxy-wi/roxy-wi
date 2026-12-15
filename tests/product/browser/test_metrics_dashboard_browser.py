"""One real dashboard, twenty servers and forty charts on a bounded request budget."""
import os

import pytest

from app.modules.common.time import utc_now
from app.modules.db.db_model import Metrics, MetricsHttpStatus, Server


pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Set ROXYWI_TEST_BROWSER=1',
)]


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
