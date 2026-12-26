"""HA service observations use the real authenticated queue and read-only stats."""
import json
from types import SimpleNamespace

import pytest

from app.modules.db.db_model import (
    HaCluster, HaClusterRouter, HaClusterSlave, InstallationTasks, OperationalAssessment,
    PacemakerCluster, Server, ServiceSetting, User, UserGroups,
)
from app.modules.operations.worker import execute_operation
from app.modules.service import service_readiness
from app.modules.service.stats import haproxy_stats
from tests.fixtures.haproxy_stats import INFO, stats_csv
from tests.product.test_proxy_diagnostics import diagnostic_host  # noqa: F401
from tests.product.test_service_map import discover


@pytest.fixture
def service_cluster(product, product_client, monkeypatch, diagnostic_host):
    standby = Server.create(server_id=33, hostname='Standby', ip='192.0.2.33',
                            group_id='1', haproxy=1, cred_id=11)
    cluster = PacemakerCluster.create(name='Product HA', group_id=1, servers=json.dumps([
        dict(server_id=11, name='one', address='192.0.2.11', nodeid=1),
        dict(server_id=33, name='two', address='192.0.2.33', nodeid=2),
    ]))
    inspection = discover(product_client)
    state = SimpleNamespace(cluster=cluster, standby=standby, inspection=inspection,
                            calls=[], first='up', second='up', listener=True, standby_listener=True)

    def runtime(ip, port, command, **options):
        state.calls.append((ip, command))
        assert command in ('show stat', 'show info')
        if command == 'show info':
            return INFO
        if ip == standby.ip and state.second == 'unreachable':
            raise TimeoutError('Private credential detail')
        good = (state.first if ip == product.server.ip else state.second) == 'up'
        check = 'L7OK' if good else 'L4CON'
        rows = [
            dict(pxname='public', svname='FRONTEND', type=0, iid=2, sid=0, status='OPEN'),
            dict(pxname='pool', svname='BACKEND', type=1, iid=3, sid=0, status='UP' if good else 'DOWN'),
            dict(pxname='pool', svname='app', type=2, iid=3, sid=1, status='UP' if good else 'DOWN',
                 weight=100, check_status=check),
            dict(pxname='other', svname='BACKEND', type=1, iid=4, sid=0, status='UP'),
        ]
        if state.listener and (ip != standby.ip or state.standby_listener):
            rows.append(dict(pxname='public', svname='https', type=3, iid=2, sid=1,
                             status='OPEN', addr='0.0.0.0:443'))
        return stats_csv(rows)

    monkeypatch.setattr(haproxy_stats, 'execute_runtime_command', runtime)
    return state


def request_body(state, **overrides):
    return dict(assessment_id=state.inspection, frontend_id='frontend:public',
                provider='pacemaker', cluster_id=state.cluster.id,
                registration_key=state.cluster.readiness_key, listener_index=0,
                backend='pool') | overrides


def enqueue(client, state, **overrides):
    response = client.post('/insights/api/services/readiness', json=request_body(state, **overrides))
    assert response.status_code == 202, response.text
    return response.json


def complete(client, queued):
    task = InstallationTasks.get_by_id(queued['task_id'])
    assert execute_operation(task.operation_id, task.id) == 'completed'
    result = client.get('/insights/api/services/readiness/' + str(queued['id']))
    assert result.status_code == 200, result.text
    assert result.headers['Cache-Control'] == 'no-store'
    assert OperationalAssessment.get_by_id(queued['id']).result.startswith('fernet:')
    return result.json['data']['report']


def test_readiness_distinguishes_open_listener_and_failed_backend(product_client, service_cluster):
    service_cluster.second = 'down'
    queued = enqueue(product_client, service_cluster)
    assert not service_cluster.calls
    report = complete(product_client, queued)
    assert [node['state'] for node in report['nodes']] == ['observed', 'unavailable']
    assert [node['listener_state'] for node in report['nodes']] == ['open', 'open']
    assert [node['backend_state'] for node in report['nodes']] == ['healthy', 'unavailable']
    assert report['backend'] == 'pool' and 'do not prove VIP ownership' in report['summary']
    assert service_cluster.calls == [(ip, cmd) for ip in ('192.0.2.11', '192.0.2.33')
                                     for cmd in ('show info', 'show stat', 'show info')]
    assert 'other' not in json.dumps(report)


def test_open_frontend_without_listener_rows_is_not_ready(product_client, service_cluster):
    service_cluster.listener = False
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert all(node['state'] == 'unknown' and node['frontend_state'] == 'open'
               and node['listener_state'] == 'unknown' for node in report['nodes'])



def test_standby_without_local_listener_is_unknown_even_if_active_is_observed(product_client, service_cluster):
    service_cluster.standby_listener = False
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert [node['state'] for node in report['nodes']] == ['observed', 'unknown']
    assert [node['listener_state'] for node in report['nodes']] == ['open', 'unknown']
    assert [node['backend_state'] for node in report['nodes']] == ['healthy', 'healthy']
    assert service_cluster.calls == [(ip, cmd) for ip in ('192.0.2.11', '192.0.2.33')
                                     for cmd in ('show info', 'show stat', 'show info')]
    assert 'do not prove VIP ownership' in report['summary']


def test_both_pools_down_reports_both_unavailable_without_failover(product_client, service_cluster):
    service_cluster.first = service_cluster.second = 'down'
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert [node['state'] for node in report['nodes']] == ['unavailable', 'unavailable']
    assert [node['backend_state'] for node in report['nodes']] == ['unavailable', 'unavailable']
    assert service_cluster.calls == [(ip, cmd) for ip in ('192.0.2.11', '192.0.2.33')
                                     for cmd in ('show info', 'show stat', 'show info')]
    assert 'do not prove VIP ownership' in report['summary']


def test_unreachable_member_remains_unknown_and_private_errors_are_not_returned(product_client, service_cluster):
    service_cluster.second = 'unreachable'
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert report['nodes'][1]['state'] == 'unknown'
    assert 'Private credential detail' not in json.dumps(report)


def test_nonproxy_member_is_unobservable_and_not_contacted(product_client, service_cluster):
    Server.update(haproxy=0).where(Server.server_id == 33).execute()
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert report['nodes'][1]['state'] == 'unknown'
    assert {ip for ip, _ in service_cluster.calls} == {'192.0.2.11'}


@pytest.mark.parametrize('overrides,status', [
    ({'backend': 'other'}, 400), ({'listener_index': 2}, 400), ({'frontend_id': 'frontend:private'}, 400),
    ({'address': '169.254.169.254'}, 400), ({'registration_key': 'a' * 32}, 409),
])
def test_unbound_selection_rejected_before_probe(product_client, service_cluster, overrides, status):
    response = product_client.post('/insights/api/services/readiness', json=request_body(service_cluster, **overrides))
    assert response.status_code == status, response.text
    assert not service_cluster.calls


def test_cross_group_and_permissions(product_client, product, service_cluster):
    other = PacemakerCluster.create(name='Private cluster', group_id=2, servers='[]')
    response = product_client.post('/insights/api/services/readiness',
                                   json=request_body(service_cluster, cluster_id=other.id))
    assert response.status_code == 404
    User.update(user_services='1').where(User.user_id == product.admin.user_id).execute()
    assert product_client.post('/insights/api/services/readiness', json=request_body(service_cluster)).status_code == 403
    assert not service_cluster.calls


@pytest.mark.parametrize('changed', ['ip', 'registration', 'membership', 'role', 'provider', 'transport'])
def test_queue_revalidates_current_identity_and_permissions(product_client, product, service_cluster, changed):
    queued = enqueue(product_client, service_cluster)
    if changed == 'ip':
        Server.update(ip='192.0.2.99').where(Server.server_id == 33).execute()
    elif changed == 'registration':
        Server.update(registration_key='f' * 32).where(Server.server_id == 33).execute()
    elif changed == 'membership':
        PacemakerCluster.update(servers=json.dumps([
            dict(server_id=11, name='one', address='192.0.2.11', nodeid=1),
            dict(server_id=22, name='other', address='192.0.2.22', nodeid=2),
        ])).where(PacemakerCluster.id == service_cluster.cluster.id).execute()
    elif changed == 'role':
        UserGroups.update(user_role_id=4).where(UserGroups.user_id == product.admin.user_id).execute()
    elif changed == 'provider':
        User.update(user_services='1').where(User.user_id == product.admin.user_id).execute()
    elif changed == 'transport':
        ServiceSetting.create(server_id=33, service='haproxy', setting='stats_transport', value='ssh')
    assert service_readiness.execute(InstallationTasks.get_by_id(queued['task_id'])) == 'failed'
    assert not service_cluster.calls
    assert not OperationalAssessment.get_by_id(queued['id']).result


def test_ongoing_assessment_is_unique_and_saved_report_is_not_exposed_after_identity_change(product_client, service_cluster):
    queued = enqueue(product_client, service_cluster)
    assert product_client.post('/insights/api/services/readiness', json=request_body(service_cluster)).status_code == 409
    complete(product_client, queued)
    Server.update(registration_key='f' * 32).where(Server.server_id == 33).execute()
    assert product_client.get('/insights/api/services/readiness/' + str(queued['id'])).status_code == 409


def test_keepalived_clusters_share_same_read_only_assessment(product_client, service_cluster):
    cluster = HaCluster.create(name='Keepalived pair', description='test', group_id=1)
    router = HaClusterRouter.create(cluster_id=cluster)
    for ident in (11, 33):
        HaClusterSlave.create(cluster_id=cluster, router_id=router, server_id=ident)
    queued = enqueue(product_client, service_cluster, provider='keepalived', cluster_id=cluster.id,
                     registration_key=cluster.readiness_key)
    report = complete(product_client, queued)
    assert [node['state'] for node in report['nodes']] == ['observed', 'observed']


def test_stale_saved_discovery_cannot_queue_new_readiness(product_client, service_cluster):
    discover(product_client)
    assert product_client.post('/insights/api/services/readiness', json=request_body(service_cluster)).status_code == 409


def test_configuration_drift_during_runtime_observation_is_stale(product_client, service_cluster, monkeypatch):
    original = service_readiness.published_endpoints.discover
    seen = 0

    def change_config(node, service):
        nonlocal seen
        result = original(node, service)
        if node.server_id == 11:
            seen += 1
            if seen == 2:
                result['fingerprint'] = 'updated'
        return result

    monkeypatch.setattr(service_readiness.published_endpoints, 'discover', change_config)
    report = complete(product_client, enqueue(product_client, service_cluster))
    assert report['nodes'][0]['state'] == 'stale'
    assert len(report['nodes']) == 1
    assert {ip for ip, _ in service_cluster.calls} == {'192.0.2.11'}


@pytest.mark.parametrize('node_id', [11, 33])
def test_running_sources_must_still_be_verified_after_stats(product_client, service_cluster, monkeypatch, node_id):
    queued = enqueue(product_client, service_cluster)
    original = service_readiness.published_endpoints.discover
    seen = 0

    def lose_verification(node, service):
        nonlocal seen
        result = original(node, service)
        if node.server_id == node_id:
            seen += 1
            if seen == 2:
                result['running_sources_verified'] = False
        return result

    monkeypatch.setattr(service_readiness.published_endpoints, 'discover', lose_verification)
    report = complete(product_client, queued)
    by_id = {node['server_id']: node for node in report['nodes']}
    assert by_id[node_id]['state'] == 'unknown'
    assert 'no longer be verified' in by_id[node_id]['reason']
    assert by_id[33 if node_id == 11 else 11]['state'] == 'observed'
    assert seen == 2


def add_listeners(state, count):
    from app.modules.operations.queue import deserialize_operation_payload as unseal, serialize_operation_payload as seal
    row = OperationalAssessment.get_by_id(state.inspection)
    report = unseal(row.result)
    front = report['inventory']['frontends'][0]
    endpoint = front['listeners'][0]
    front['listeners'] = [dict(endpoint, port=443 if i == 0 else 8442 + i) for i in range(count)]
    row.result = seal(report)
    row.save()


def add_keepalived_members(count):
    cluster = HaCluster.create(name=f'{count} members', description='test', group_id=1)
    router = HaClusterRouter.create(cluster_id=cluster)
    for ident in [11, 33] + list(range(100, 100 + count - 2)):
        if Server.get_or_none(Server.server_id == ident) is None:
            Server.create(server_id=ident, hostname=f'Member {ident}', ip=f'192.0.2.{ident}',
                          group_id='1', haproxy=1, cred_id=11)
        HaClusterSlave.create(cluster_id=cluster, router_id=router, server_id=ident)
    return cluster


def test_readiness_limits_preserve_indices_and_report_specific_errors(product_client, service_cluster):
    add_listeners(service_cluster, 129)
    cluster = add_keepalived_members(16)
    selection = dict(provider='keepalived', cluster_id=cluster.id, registration_key=cluster.readiness_key)
    before = InstallationTasks.select().count()
    invalid = product_client.post('/insights/api/services/readiness',
                                  json=request_body(service_cluster, listener_index=128, **selection))
    assert invalid.status_code == 400
    assert 'first 128 listeners' in invalid.json['error']
    assert InstallationTasks.select().count() == before
    accepted = enqueue(product_client, service_cluster, listener_index=127, **selection)
    task = InstallationTasks.get_by_id(accepted['task_id'])
    from app.modules.operations.queue import deserialize_operation_payload as unseal
    assert unseal(task.operation_payload)['selection']['listener']['port'] == 8442 + 127
    assert len(task.server_ids) == 16

    other = add_keepalived_members(17)
    invalid = product_client.post('/insights/api/services/readiness', json=request_body(
        service_cluster, provider='keepalived', cluster_id=other.id, registration_key=other.readiness_key))
    assert invalid.status_code == 400
    assert 'no more than 16 members' in invalid.json['error']
    assert InstallationTasks.select().count() == before + 1
    assert not service_cluster.calls
