import os

import pytest
from playwright.sync_api import expect

from app.modules.db.db_model import InstallationTasks
from app.modules.service import service_readiness
from tests.product.test_service_readiness import service_cluster, add_listeners, add_keepalived_members  # noqa: F401
from tests.product.test_proxy_diagnostics import diagnostic_host  # noqa: F401

pytestmark = [pytest.mark.browser, pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1',
                                                     reason='Requires Chromium')]


def test_select_service_readiness_and_view_member_runtime_evidence(logged_in, product_url, service_cluster):
    page = logged_in
    add_listeners(service_cluster, 2)
    service_cluster.second = 'down'
    page.goto(product_url + '/insights/services/haproxy')
    page.get_by_role('button', name='HA service readiness', exact=True).click()
    expect(page.locator('#map-readiness-cluster option')).to_have_count(1)
    expect(page.locator('#map-readiness-listener option')).to_have_count(2)
    expect(page.locator('#map-readiness-backend option')).to_have_count(1)
    expect(page.locator('#map-readiness-cluster-button')).to_contain_text('Product HA')
    expect(page.locator('#map-readiness-listener-button')).to_contain_text(':443')
    expect(page.locator('#map-readiness-backend-button')).to_contain_text('pool')
    with page.expect_response('**/services/readiness') as queued:
        page.get_by_role('button', name='Inspect service readiness').click()
    assert queued.value.status == 202
    assert queued.value.request.post_data_json['backend'] == 'pool'
    assert service_readiness.execute(InstallationTasks.get_by_id(queued.value.json()['task_id'])) == 'completed'
    report = page.locator('#map-readiness-report')
    expect(report).to_contain_text('observed', timeout=10000)
    expect(report).to_contain_text('unavailable')
    expect(report).to_contain_text('Standby')
    expect(page.locator('#map-readiness-message')).to_contain_text('do not prove VIP ownership')

    page.locator('#map-readiness-listener-button').click()
    page.get_by_role('option', name='0.0.0.0:8443', exact=True).click()
    expect(report.locator('li')).to_have_count(0)
    expect(page.locator('#map-readiness-message')).to_have_text('')
    expect(page.locator('#map-readiness-listener-button')).to_contain_text(':8443')


@pytest.mark.parametrize('old_error', [False, True])
def test_new_readiness_submission_ignores_old_report_and_error(logged_in, product_url, product_client, service_cluster, old_error):
    page = logged_in
    page.goto(product_url + '/insights/services/haproxy')
    page.get_by_role('button', name='HA service readiness', exact=True).click()
    run = page.get_by_role('button', name='Inspect service readiness')
    with page.expect_response('**/services/readiness') as previous:
        run.click()
    old = previous.value.json()
    assert service_readiness.execute(InstallationTasks.get_by_id(old['task_id'])) == 'completed'
    report = page.locator('#map-readiness-report')
    expect(report.locator('li')).to_have_count(2, timeout=10000)
    old_payload = product_client.get('/insights/api/services/readiness/' + str(old['id'])).json
    page.get_by_role('dialog', name='HA service readiness').get_by_role('button', name='Close').click()
    held = []
    old_url = '**/services/readiness/' + str(old['id'])
    page.route(old_url, lambda route: held.append(route))
    page.get_by_role('button', name='HA service readiness', exact=True).click()
    expect(run).to_be_enabled()
    page.wait_for_function("document.querySelector('#map-readiness-report').children.length === 0")
    with page.expect_response('**/services/readiness') as new:
        run.click()
    assert new.value.status == 202
    expect(run).to_be_disabled()
    for field in ('cluster', 'listener', 'backend'):
        expect(page.locator('#map-readiness-' + field + '-button')).to_have_attribute('aria-disabled', 'true')
    assert len(held) == 1
    with page.expect_response(old_url):
        held[0].fulfill(status=409 if old_error else 200,
                        json={'error': 'Old error'} if old_error else old_payload)
    expect(page.locator('#map-readiness-message')).to_contain_text('created')
    expect(report.locator('li')).to_have_count(0)
    expect(run).to_be_disabled()
    assert service_readiness.execute(InstallationTasks.get_by_id(new.value.json()['task_id'])) == 'completed'
    expect(report.locator('li')).to_have_count(2, timeout=10000)
    expect(run).to_be_enabled()


def test_readiness_menu_disables_out_of_range_choices(logged_in, product_url, service_cluster):
    add_listeners(service_cluster, 129)
    cluster = add_keepalived_members(16)
    add_keepalived_members(17)
    page = logged_in
    page.goto(product_url + '/insights/services/haproxy')
    page.get_by_role('button', name='HA service readiness', exact=True).click()
    expect(page.locator('#map-readiness-limits')).to_be_visible()
    page.locator('#map-readiness-cluster-button').click()
    expect(page.get_by_role('option', name='keepalived: 17 members (maximum 16 members)', exact=True)).to_be_disabled()
    page.get_by_role('option', name='keepalived: 16 members', exact=True).click()
    expect(page.locator('#map-readiness-cluster-button')).to_contain_text('16 members')
    page.locator('#map-readiness-listener-button').click()
    expect(page.get_by_role('option', name='0.0.0.0:8570 (maximum 128 listeners)', exact=True)).to_be_disabled()
    page.get_by_role('option', name='0.0.0.0:8569', exact=True).click()
    expect(page.locator('#map-readiness-listener')).to_have_value('127')
    from app.modules.db.db_model import HaClusterRouter, HaClusterSlave
    router = HaClusterRouter.get(HaClusterRouter.cluster_id == cluster.id)
    grew = HaClusterSlave.create(cluster_id=cluster, router_id=router, server_id=114)
    count = InstallationTasks.select().count()
    with page.expect_response('**/services/readiness') as rejected:
        page.get_by_role('button', name='Inspect service readiness').click()
    assert rejected.value.status == 400
    expect(page.locator('#map-readiness-message')).to_contain_text('no more than 16 members')
    assert InstallationTasks.select().count() == count
    grew.delete_instance()
    with page.expect_response('**/services/readiness') as queued:
        page.get_by_role('button', name='Inspect service readiness').click()
    assert queued.value.status == 202
    assert queued.value.request.post_data_json['listener_index'] == 127
