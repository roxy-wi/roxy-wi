"""Read-only, service-specific runtime observations on registered HA members.

Do not use these results as automatic failover eligibility decisions. A runtime
frontend can be OPEN when a particular socket is not observable; only explicit
listener statistics identify its address. Routing expressions, VIP ownership
and request delivery are outside this assessment.
"""
from typing import Literal
from uuid import uuid4

from peewee import SqliteDatabase
from pydantic import BaseModel, ConfigDict, Field

from app.modules.common.execution_context import group_settings
from app.modules.common.time import utc_iso, utc_now
from app.modules.db import service as service_sql, sql, user as user_sql
from app.modules.db.db_model import InstallationTasks, OperationalAssessment, User
from app.modules.operations.queue import (
    deserialize_operation_payload as unseal, serialize_operation_payload as seal,
)
from app.modules.roxywi import logger
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiPermissionError, RoxywiResourceNotFound, RoxywiValidationError
from app.modules.service import ha_readiness, proxy_assessments, published_endpoints, service_map
from app.modules.service.ha_access import has_provider_access
from app.modules.service.stats import haproxy_stats


KIND = 'service-readiness'
MAX_NODES = 16
MAX_LISTENERS = 128
SUMMARY = ('Read-only runtime observations for the selected listener and candidate backend pool. '
           'They do not prove VIP ownership, failover, conditional routing or end-to-end service health.')


class ReadinessRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    assessment_id: int = Field(gt=0)
    frontend_id: str = Field(min_length=1, max_length=255)
    provider: Literal['keepalived', 'pacemaker']
    cluster_id: int = Field(gt=0)
    registration_key: str = Field(min_length=32, max_length=32)
    listener_index: int = Field(ge=0, lt=MAX_LISTENERS)
    backend: str = Field(min_length=1, max_length=255)


def access(group_id, user_id, provider, *, probe):
    actor = User.get_or_none(User.user_id == user_id)
    role = user_sql.get_user_role_in_group(user_id, group_id)
    if (not actor or not actor.enabled or role is None or (probe and role > 3)
            or '1' not in user_sql.select_user_services(user_id).split()
            or not has_provider_access(user_id, provider)):
        raise RoxywiPermissionError('HAProxy and selected HA provider access are required')


def runtime_identity(server):
    """Pin configured observation transport alongside immutable registration."""
    identity = proxy_assessments.identity(server, 'haproxy')
    settings = {row.setting: row.value for row in
                service_sql.select_service_settings(server.server_id, 'haproxy')}
    identity['stats'] = {
        'transport': settings.get('stats_transport', 'tcp'),
        'socket': settings.get('stats_socket', haproxy_stats.DEFAULT_STATS_SOCKET),
        'port': str(sql.get_setting('haproxy_sock_port', group_id=server.group_id)),
    }
    return identity


def context(body, group_id, user_id, *, probe):
    """Re-establish all authority and selection from existing registered objects."""
    access(group_id, user_id, body.provider, probe=probe)
    source = proxy_assessments.get(body.assessment_id, group_id, user_id)
    if source.kind != 'service-map' or not source.subject.startswith('haproxy:') or not source.result:
        raise ValueError('Select a completed HAProxy publication discovery')
    server = proxy_assessments.bound_server(source)
    if source.id not in {row.id for row in service_map.latest(group_id, 'haproxy')}:
        raise RoxywiConflictError('Publication discovery was superseded; refresh the service map')
    report = unseal(source.result)
    if report['identity'] != proxy_assessments.identity(server, 'haproxy'):
        raise RoxywiConflictError('Proxy identity changed; discover the service again')
    matches = [front for front in report['inventory']['frontends'] if front['id'] == body.frontend_id]
    if len(matches) != 1:
        raise ValueError('Select one discovered frontend')
    front = matches[0]
    if body.backend not in front.get('backend_names', []) or body.listener_index >= len(front['listeners']):
        raise RoxywiValidationError('Select one discovered listener and candidate backend pool; rediscover if needed')
    listener = front['listeners'][body.listener_index]
    if not listener.get('host') or not isinstance(listener.get('port'), int):
        raise ValueError('Selected listener is unavailable; rediscover the publication')
    # Named sockets, Unix paths and arbitrary user-supplied destinations are
    # never used; only a parsed address from the exact selected snapshot.
    cluster, nodes = ha_readiness.subject(body.provider, body.cluster_id, group_id)
    if cluster.readiness_key != body.registration_key:
        raise RoxywiConflictError('Cluster registration changed; refresh the service map')
    if server.server_id not in {node.server_id for _, node in nodes}:
        raise ValueError('Publication proxy is not a member of this cluster')
    if len(nodes) > MAX_NODES:
        raise RoxywiValidationError('Select a cluster with no more than 16 members; refresh the service map')
    checked = {}
    for _, node in nodes:
        # Membership supplied by the existing HA topology, not by a client.
        checked[str(node.server_id)] = {
            'identity': runtime_identity(node) if node.haproxy else proxy_assessments.identity(node, 'haproxy'),
            'haproxy': bool(node.haproxy),
        }
    selection = {
        'anchor': server.server_id, 'anchor_key': source.server_registration_key,
        'fingerprint': report['inventory']['fingerprint'],
        'cluster_name': cluster.name, 'registration_key': cluster.readiness_key,
        'frontend_id': front['id'], 'frontend': front['id'].split(':', 1)[1], 'listener': listener,
        'backend': body.backend, 'members': checked,
    }
    return cluster, nodes, selection


def enqueue(body, group_id, user_id):
    database = OperationalAssessment._meta.database
    with database.atomic('IMMEDIATE') if isinstance(database, SqliteDatabase) else database.atomic():
        cluster, nodes, selection = context(body, group_id, user_id, probe=True)
        ha_readiness.lock_registration(cluster, group_id)
        subject = ha_readiness.subject_key(body.provider, cluster)
        if OperationalAssessment.select().join(
                InstallationTasks, on=(OperationalAssessment.task_id == InstallationTasks.id)).where(
                (OperationalAssessment.group_id == group_id) & (OperationalAssessment.kind == KIND)
                & (OperationalAssessment.subject == subject)
                & InstallationTasks.status.in_(('created', 'published', 'running'))).exists():
            raise RoxywiConflictError('A service readiness assessment is already queued for this cluster')
        row = OperationalAssessment.create(group_id=group_id, user_id=user_id, kind=KIND, subject=subject,
                                           server_registration_key=selection['anchor_key'])
        task = InstallationTasks.create(
            service_name='HA service readiness: ' + cluster.name, group_id=group_id, user_id=user_id,
            server_ids=[node.server_id for _, node in nodes], operation_id=str(uuid4()), operation_type=KIND,
            status='created', updated_at=utc_now(), operation_payload=seal({
                'assessment_id': row.id, 'request': body.model_dump(), 'selection': selection,
            }))
        row.task_id = task.id
        row.save()
    return row


def endpoint(address):
    # Some runtime versions prefix statistics addresses with an IP family.
    if not isinstance(address, str):
        return None
    address = address.removeprefix('ipv4@').removeprefix('ipv6@')
    value = published_endpoints.endpoint(address, listener=True)
    if value and value['host'] == '*':
        # No family in the runtime response is ambiguous; do not treat as
        # evidence for an IPv4 or IPv6 wildcard.
        return None
    return value


def runtime_observation(rows, frontend, listener, backend):
    """Return bounded status evidence, not the unrelated Runtime API payload."""
    found_front = [row for row in rows if row['kind'] == 'frontend' and row['proxy'] == frontend]
    front_state = 'unknown'
    if len(found_front) == 1:
        state = found_front[0]['state']
        front_state = 'open' if state == 'up' else 'unavailable' if state in ('down', 'maint', 'drain', 'nolb') else 'unknown'
    matches = [row for row in rows if row['kind'] == 'listener' and row['proxy'] == frontend
               and endpoint(row.get('address')) == {key: listener[key] for key in ('host', 'port', 'scheme')}]
    listener_state = 'unknown'
    if len(matches) == 1 and not listener.get('address_family'):
        state = matches[0]['state']
        listener_state = 'open' if state == 'up' else 'unavailable' if state in ('down', 'maint', 'drain', 'nolb') else 'unknown'
    pools = [row for row in rows if row['kind'] == 'backend' and row['proxy'] == backend]
    members = [row for row in rows if row['kind'] == 'server' and row['proxy'] == backend]
    pool_state = 'unknown'
    healthy = 0
    observed_members = 0
    if len(pools) == 1 and len(members) <= 1024:
        for member in members:
            if member['state'] in ('up', 'down', 'maint', 'drain', 'nolb'):
                observed_members += 1
            if (member.get('status') == 'UP' and (member['metrics'].get('weight') or 0) > 0
                    and member['metrics'].get('check_status') in ('L4OK', 'L6OK', 'L7OK', 'L7OKC')):
                healthy += 1
        if pools[0]['state'] == 'down':
            pool_state = 'unavailable'
        elif pools[0]['state'] == 'up' and healthy:
            pool_state = 'healthy'
    states = (front_state, listener_state, pool_state)
    state = ('unavailable' if 'unavailable' in states else
             'observed' if states == ('open', 'open', 'healthy') else 'unknown')
    return dict(state=state, frontend_state=front_state, listener_state=listener_state,
                backend_state=pool_state, healthy_members=healthy, observed_members=observed_members)


def observe(node, selection):
    base = dict(server_id=node.server_id, name=node.hostname, observed_at=utc_iso(utc_now()),
                state='unknown', frontend_state='unknown', listener_state='unknown',
                backend_state='unknown', healthy_members=0, observed_members=0)
    if not node.haproxy:
        return dict(base, reason='HAProxy is not registered on this cluster member')
    try:
        # Fresh discovery only reads authorized configuration, not the selected
        # service's network path. Bind names to current configuration before
        # interpreting runtime counters; never guess a matching frontend.
        found = published_endpoints.discover(node, 'haproxy')
        matches = [f for f in found['frontends'] if f['id'].split(':', 1)[1] == selection['frontend']]
        front = matches[0] if len(matches) == 1 and matches[0]['id'] == selection['frontend_id'] else None
        if node.server_id == selection['anchor'] and found['fingerprint'] != selection['fingerprint']:
            return dict(base, state='stale', reason='Publication configuration changed after discovery')
        if (not front or selection['listener'] not in front['listeners']
                or selection['backend'] not in front.get('backend_names', [])):
            return dict(base, reason='Selected frontend, listener or pool was not found on this member')
        if not found['running_sources_verified']:
            return dict(base, reason='Running configuration sources could not be verified')
        snapshot = haproxy_stats.collect_overview(node)
        after = published_endpoints.discover(node, 'haproxy')
        if after['fingerprint'] != found['fingerprint']:
            return dict(base, state='stale', reason='Configuration changed during observation')
        if not after['running_sources_verified']:
            return dict(base, reason='Running configuration sources could no longer be verified after observing Stats')
        result = runtime_observation(snapshot['rows'], selection['frontend'], selection['listener'], selection['backend'])
        reasons = {
            'observed': 'Selected runtime frontend and socket are open; checked backend members are healthy',
            'unavailable': 'The runtime frontend, listener or backend reports unavailable',
            'unknown': 'Not all runtime evidence is available (listener socket stats or checked backend required)',
        }
        return dict(base | result, observed_at=snapshot['collected_at'], reason=reasons[result['state']])
    except Exception as error:
        logger.error('HA service observation failed', server_id=node.server_id, error_type=type(error).__name__)
        return dict(base, reason='Configuration or read-only Runtime API could not be inspected')


def task_payload(row, task):
    if (not task or task.group_id_id != row.group_id or task.user_id_id != row.user_id
            or task.id != row.task_id or task.operation_type != KIND):
        raise RoxywiResourceNotFound('Service readiness task not found')
    payload = unseal(task.operation_payload)
    if payload['assessment_id'] != row.id:
        raise RoxywiResourceNotFound('Service readiness task does not belong to this report')
    return ReadinessRequest.model_validate(payload['request']), payload['selection']


def validate_context(row, body, expected, group_id, user_id, *, probe):
    cluster, nodes, actual = context(body, group_id, user_id, probe=probe)
    if (actual != expected or row.subject != ha_readiness.subject_key(body.provider, cluster)
            or row.server_registration_key != actual['anchor_key']):
        raise RoxywiConflictError('Cluster, publication or member identity changed; run a fresh assessment')
    return nodes


def public(assessment_id, group_id, user_id):
    row = OperationalAssessment.get_or_none((OperationalAssessment.id == assessment_id)
                                              & (OperationalAssessment.group_id == group_id)
                                              & (OperationalAssessment.kind == KIND))
    if row is None:
        raise RoxywiResourceNotFound('Service readiness assessment not found')
    task = InstallationTasks.get_or_none(InstallationTasks.id == row.task_id)
    body, expected = task_payload(row, task)
    validate_context(row, body, expected, group_id, user_id, probe=False)
    if task.status in ('completed', 'failed') and not row.result:
        row = OperationalAssessment.get_by_id(row.id)
    return dict(id=row.id, status=task.status, error=task.error,
                report=unseal(row.result) if row.result else None)


def execute(task):
    task = InstallationTasks.get_by_id(task.id)
    if task.status in ('completed', 'failed'):
        return task.status
    try:
        row = OperationalAssessment.get((OperationalAssessment.task_id == task.id)
                                        & (OperationalAssessment.group_id == task.group_id_id)
                                        & (OperationalAssessment.kind == KIND))
        body, expected = task_payload(row, task)
        nodes = validate_context(row, body, expected, task.group_id_id, task.user_id_id, probe=True)
        observations = []
        with group_settings(task.group_id_id):
            for _, node in sorted(nodes, key=lambda pair: pair[1].server_id != expected['anchor']):
                # Revalidate before contact, including permission changes
                # after a prior member was observed.
                fresh = validate_context(row, body, expected, task.group_id_id, task.user_id_id, probe=True)
                current = next(server for _, server in fresh if server.server_id == node.server_id)
                observation = observe(current, expected)
                observations.append(observation)
                if current.server_id == expected['anchor'] and observation['state'] == 'stale':
                    break
                InstallationTasks.update(updated_at=utc_now()).where(InstallationTasks.id == task.id).execute()
        report = dict(summary=SUMMARY, frontend=expected['frontend'], listener=expected['listener'],
                      backend=expected['backend'], nodes=observations, observed_at=utc_iso(utc_now()))
        database = OperationalAssessment._meta.database
        with database.atomic('IMMEDIATE') if isinstance(database, SqliteDatabase) else database.atomic():
            validate_context(row, body, expected, task.group_id_id, task.user_id_id, probe=True)
            OperationalAssessment.update(result=seal(report)).where(
                (OperationalAssessment.id == row.id) & (OperationalAssessment.task_id == task.id)
                & (OperationalAssessment.result == '')).execute()
        state, error = 'completed', None
    except Exception as exc:
        logger.error('HA service readiness assessment failed', task_id=task.id, error_type=type(exc).__name__)
        state, error = 'failed', 'Service readiness assessment failed; refresh the publication, permissions and cluster'
    InstallationTasks.update(status=state, error=error, finish_date=utc_now(), updated_at=utc_now()).where(
        (InstallationTasks.id == task.id) & InstallationTasks.status.not_in(('completed', 'failed'))).execute()
    return InstallationTasks.get_by_id(task.id).status
