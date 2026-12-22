from datetime import timedelta

import pytest

from app.modules.common.time import utc_now
from app.modules.db.db_model import ApacheMetrics, NginxMetrics, Metrics, Server, UserGroups


@pytest.mark.parametrize('role', [1, 3])
@pytest.mark.parametrize('service,model', [('haproxy', Metrics), ('nginx', NginxMetrics), ('apache', ApacheMetrics)])
def test_table_metrics_are_scoped_to_active_group(product_client, product, service, model, role):
    Server.update(**{service: 1, service + '_metrics': 1}).execute()
    UserGroups.update(user_role_id=role).where(UserGroups.user_id == product.admin.user_id).execute()
    disabled = Server.create(ip='192.0.2.90', hostname='disabled-metric-server', group_id='1', enabled=0,
                           **{service: 1, service + '_metrics': 1})
    for server, value in ((product.server, 42), (product.other, 901), (disabled, 902)):
        kwargs = dict(serv=server.ip, date=utc_now() - timedelta(minutes=5))
        if service == 'haproxy':
            kwargs.update(curr_con=value, cur_ssl_con=0, sess_rate=value, max_sess_rate=value)
        else:
            kwargs.update(conn=value)
        model.create(**kwargs)
    response = product_client.get(f'/metrics/{service}/table-metrics')
    assert response.status_code == 200
    assert product.server.hostname in response.text
    assert '42.0' in response.text
    assert product.other.hostname not in response.text
    assert product.other.ip not in response.text
    assert disabled.hostname not in response.text
    assert '901.0' not in response.text


@pytest.mark.parametrize('service', ['haproxy', 'nginx', 'apache'])
def test_table_metrics_rejects_removed_membership(product_client, product, service):
    UserGroups.delete().where((UserGroups.user_id == product.admin.user_id) &
                             (UserGroups.user_group_id == 1)).execute()
    response = product_client.get(f'/metrics/{service}/table-metrics')
    assert response.status_code in (401, 403)
