import pytest

from app.modules.db.db_model import InstallationTasks, UserGroups
from app.modules.service.haproxy_releases import Target


DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')
UNKNOWN = Target('unknown', '1', '', 'x86_64', '')


def test_release_list_reads_only_the_authorized_target(product_client, product, monkeypatch):
    UserGroups.update(user_role_id=2).where(UserGroups.user_id == product.admin.user_id).execute()
    probed = []
    def inspect(ip):
        probed.append(ip)
        return DEBIAN, ['1:3.0.12-2']
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target', inspect)
    private = product_client.get(f'/install/haproxy/releases/{product.other.server_id}')
    assert private.status_code == 403
    assert not probed
    response = product_client.get(f'/install/haproxy/releases/{product.server.server_id}')
    assert response.status_code == 200
    assert probed == [product.server.ip]
    result = {choice['version']: choice for choice in response.json['choices']}
    assert result['3.0']['availability'] == 'configured'
    assert result['3.4']['availability'] == 'optional_source'
    assert result['2.8']['availability'] == 'unavailable'


@pytest.mark.parametrize('target,version,opt_in,message', [
    (ROCKY, '3.4', True, 'not available'),
    (ROCKY, '2.8', True, 'not supported'),
    (UNKNOWN, 'system', False, 'refresh server information'),
    (DEBIAN, '3.4', False, 'explicit authorization'),
])
def test_unavailable_or_unapproved_selection_is_not_queued(
        product_client, product, monkeypatch, target, version, opt_in, message):
    monkeypatch.setattr('app.modules.service.haproxy_target.inspect_target',
                        lambda *_: (target, ['2.8.12'] if target == ROCKY else []))
    before = InstallationTasks.select().count()
    response = product_client.post(f'/install/haproxy/{product.server.server_id}', json={
        'services': {'haproxy': {'container_engine': 'native', 'enabled': True}},
        'servers': [{'id': product.server.server_id, 'version': version, 'configure_haproxy_apt': opt_in}],
    })
    assert response.status_code == 400
    assert message in response.json['error']
    assert InstallationTasks.select().count() == before
