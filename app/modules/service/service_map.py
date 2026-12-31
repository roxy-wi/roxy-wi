"""Configuration-derived publication paths with immutable operator confirmations."""
import ipaddress
import json
from pydantic import BaseModel, ConfigDict, Field, field_validator
from peewee import SqliteDatabase, fn
from app.modules.common.time import utc_now, utc_iso
from app.modules.db.db_model import (Server, OperationalAssessment, PublishedServiceConfirmation,
    HaCluster, HaClusterSlave, HaClusterVip, PacemakerCluster)
from app.modules.db import user as user_sql
from app.modules.operations.queue import deserialize_operation_payload as unseal
from app.modules.roxywi.exception import RoxywiConflictError
from app.modules.service import proxy_assessments as assessments, published_endpoints as inventory


class Confirmation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    assessment_id: int = Field(gt=0)
    frontend_id: str = Field(min_length=1, max_length=255)
    domain: str = Field(min_length=1, max_length=253)
    note: str = Field(min_length=5, max_length=1000)

    @field_validator('domain')
    @classmethod
    def valid_domain(cls, value):
        return inventory.domain(value)


def discover(server, service, heartbeat=lambda: None):
    found = inventory.discover(server, service)
    heartbeat()
    try: addresses = assessments.interfaces(server)
    except Exception: addresses = []
    heartbeat()
    return dict(inventory=found, addresses=addresses, identity=assessments.identity(server, service),
        observed_at=utc_iso(utc_now()), summary='Configuration-derived publication paths; conditional routes remain candidates.')


def latest(group_id, service=None):
    # Bounds avoid silently truncating a group-wide view. A failed refresh retains
    # its preceding successful snapshot and is separately visible in pending/history.
    ids = OperationalAssessment.select(fn.MAX(OperationalAssessment.id)).join(Server, on=(
        (OperationalAssessment.server_registration_key == Server.registration_key) &
        (Server.group_id == str(group_id)))).where((OperationalAssessment.group_id == group_id) &
        (OperationalAssessment.kind == 'service-map') & (OperationalAssessment.result != ''))
    if service is not None:
        ids = ids.where(OperationalAssessment.subject.startswith(f'{service}:'))
    ids = ids.group_by(OperationalAssessment.subject)
    rows = list(OperationalAssessment.select().where(OperationalAssessment.id.in_(ids)).order_by(OperationalAssessment.id.desc()).limit(257))
    if len(rows) > 256: raise ValueError('Service map exceeds 256 proxy bindings; narrow the active group')
    return rows


def confirm(body, group_id, user_id):
    database = OperationalAssessment._meta.database
    with database.atomic('IMMEDIATE') if isinstance(database, SqliteDatabase) else database.atomic():
        row = assessments.get(body.assessment_id, group_id, user_id)
        if not isinstance(database, SqliteDatabase):
            OperationalAssessment.select().where(OperationalAssessment.id == row.id).for_update().get()
        if row.kind != 'service-map' or not row.result: raise ValueError('Select a completed discovery')
        service, ident = row.subject.split(':')
        if row.id not in {item.id for item in latest(group_id, service)}:
            raise RoxywiConflictError('Discovery was superseded; refresh the map before confirming')
        server = assessments.authorize(int(ident), service, group_id, user_id, probe=True)
        report = unseal(row.result)
        if report['identity'] != assessments.identity(server, service):
            raise RoxywiConflictError('Proxy identity/runtime changed; discover it again')
        if body.frontend_id not in {front['id'] for front in report['inventory']['frontends']}:
            raise ValueError('Select a discovered frontend')
        existing = PublishedServiceConfirmation.get_or_none((PublishedServiceConfirmation.group_id == group_id) &
            (PublishedServiceConfirmation.assessment_id == row.id) & (PublishedServiceConfirmation.frontend_id == body.frontend_id) &
            (PublishedServiceConfirmation.domain == body.domain))
        if existing: return existing
        if PublishedServiceConfirmation.select().where(PublishedServiceConfirmation.assessment_id == row.id).count() >= 1024:
            raise ValueError('This discovery already has 1024 confirmations')
        return PublishedServiceConfirmation.create(group_id=group_id, user_id=user_id, assessment_id=row.id,
            frontend_id=body.frontend_id, domain=body.domain, fingerprint=report['inventory']['fingerprint'], note=body.note)


def ha_dependencies(group_id, user_id, allowed):
    """Read registered topology once per map, regardless of proxy count."""
    grants = user_sql.select_user_services(user_id).split()
    if not {'5', '7'}.intersection(grants): return {}
    result = {}
    clusters = list(HaCluster.select().where(HaCluster.group_id == int(group_id))) if '5' in grants else []
    cluster_ids = [cluster.id for cluster in clusters]
    members = {}; vips = {}
    if cluster_ids:
        for item in HaClusterSlave.select().where(HaClusterSlave.cluster_id.in_(cluster_ids)):
            members.setdefault(item.cluster_id_id, set()).add(item.server_id_id)
        for item in HaClusterVip.select().where(HaClusterVip.cluster_id.in_(cluster_ids)):
            vips.setdefault(item.cluster_id_id, []).append(item.vip)
    for cluster in clusters:
        nodes = members.get(cluster.id, set()) & allowed
        dependency = dict(provider='keepalived', id=cluster.id, name=cluster.name, members=sorted(nodes),
            vips=vips.get(cluster.id, []), evidence='registered topology')
        for node in nodes: result.setdefault(node, []).append(dependency)
    for cluster in (PacemakerCluster.select().where(PacemakerCluster.group_id == int(group_id)) if '7' in grants else []):
        nodes = {int(item['server_id']) for item in json.loads(cluster.servers)} & allowed
        dependency = dict(provider='pacemaker', id=cluster.id, name=cluster.name, members=sorted(nodes),
            vips=[], evidence='registered membership; current resource placement is not inferred')
        for node in nodes: result.setdefault(node, []).append(dependency)
    return result


def registered_address(value):
    # The inventory normalizes IP literals. Match equivalent spellings without
    # resolving DNS or collapsing IPv4-mapped IPv6 into IPv4 registrations.
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return value


def view(group_id, user_id, impact_node=None, *, service=None):
    registry = {}
    registered_ids = set()
    for row in Server.select(Server.server_id, Server.ip).where(Server.group_id == str(group_id)):
        registered_ids.add(row.server_id)
        registry.setdefault(registered_address(row.ip), set()).add(row.server_id)
    if impact_node is not None and impact_node not in registered_ids: raise ValueError('Select a registered node in this group')
    rows = []; omitted = 0; topology = None
    for snapshot in latest(group_id, service):
        snapshot_service, _ = snapshot.subject.split(':')
        try:
            server = assessments.bound_server(snapshot)
            assessments.authorize(server.server_id, snapshot_service, group_id, user_id)
        except Exception: omitted += 1; continue
        report = unseal(snapshot.result); found = report['inventory']; identity_current = report['identity'] == assessments.identity(server, snapshot_service)
        if topology is None: topology = ha_dependencies(group_id, user_id, registered_ids)
        dependencies = topology.get(server.server_id, [])
        confirmations = list(PublishedServiceConfirmation.select().where((PublishedServiceConfirmation.group_id == group_id) &
            (PublishedServiceConfirmation.assessment_id == snapshot.id)).order_by(PublishedServiceConfirmation.id).limit(1025))
        if len(confirmations) > 1024: raise ValueError('Too many confirmations for this snapshot')
        by_frontend = {}
        for confirmation in confirmations:
            if confirmation.fingerprint == found['fingerprint']:
                by_frontend.setdefault(confirmation.frontend_id, {})[confirmation.domain] = confirmation
        for front in found['frontends']:
            confirmed = by_frontend.get(front['id'], {})
            domains = sorted(set(front['domains']) | set(confirmed)) or ['']
            impact = {server.server_id: 'proxy host'}
            for dependency in dependencies:
                for node in dependency['members']: impact.setdefault(node, 'HA dependency (failover may preserve service)')
            for backend in front['backends']:
                matches = registry.get(registered_address(backend['host']), set())
                # Multiple registrations of the same address are ambiguous;
                # retain the backend evidence but do not guess its node ID.
                if len(matches) == 1:
                    impact.setdefault(next(iter(matches)), 'configured backend candidate')
            if impact_node is not None and impact_node not in impact: continue
            for name in domains:
                confirmation = confirmed.get(name)
                rows.append(dict(assessment_id=snapshot.id, server_id=server.server_id, server=server.hostname, ip=server.ip,
                    service=snapshot_service, frontend_id=front['id'], frontend=front['name'], domain=name,
                    domain_origin='discovered' if name in front['domains'] else 'operator-supplied' if name else 'unknown',
                    relationship='confirmed' if confirmation else 'discovered',
                    confirmation=dict(id=confirmation.id, user_id=confirmation.user_id, at=utc_iso(confirmation.created_at), note=confirmation.note) if confirmation else None,
                    listeners=front['listeners'], addresses=report['addresses'], backends=front['backends'], tls=front['tls'],
                    ha=dependencies, impact=[dict(server_id=node, reason=reason) for node, reason in sorted(impact.items())],
                    identity_current=identity_current, observed_at=report['observed_at'], fingerprint=found['fingerprint'],
                    partial=found['partial'] or bool(front['unsupported_backends'] or front['not_inventoried']),
                    freshness='last discovery; loaded configuration and active failover are not proven',
                    certificate='Run a served-TLS assessment for this domain; a configured certificate file is not client evidence'))
    return dict(data=rows, omitted=omitted, impact_node=impact_node,
        summary='Paths and impact are candidates, not an outage prediction. Confirmations apply only to the displayed snapshot.')
