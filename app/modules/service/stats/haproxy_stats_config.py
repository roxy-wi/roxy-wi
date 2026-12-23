"""Shared safeguards and configuration persistence for HAProxy Stats changes."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import hashlib
import json
import secrets
import re
import time
from copy import deepcopy
from ipaddress import ip_address
from pathlib import Path
from flask import g

from app.modules.config import config, common as config_common, deployment_policy
from app.modules.db import add as add_sql, sql
from app.modules.db.db_model import Server, StatsConfigConfirmation
from app.modules.roxywi import common
from app.modules.roxywi.error_handler import safe_error_message
from app.modules.roxywi.exception import RoxywiPermissionError, RoxywiResourceNotFound
from app.modules.service import container_settings
from app.modules.service.stats.haproxy_stats import StatsError
from app.modules.service.haproxy_targets import linked_servers, lock_servers


class ChangeError(StatsError):
    incomplete_code: str
    settings_code: str

    def __init__(self, code: str, nodes: list[dict[str, str]]) -> None:
        super().__init__(code, 502)
        self.nodes = nodes


def targets(server: Server) -> list[Server]:
    """Keep the existing selected-node -> direct replicas propagation topology."""
    nodes = linked_servers(server)
    for node in nodes:
        if not node.haproxy:
            raise StatsError('unsupported_target', 409)
        try:
            deployment_policy.require_direct_deployment_for_server(node.ip, 'haproxy', action='save')
        except RoxywiPermissionError as exc:
            raise StatsError('maxconn_policy', 403) from exc
    return nodes


def require_targets(server: Server, expected: list[str]) -> list[Server]:
    current = common.require_server_access(server.ip)
    if (current.server_id, current.registration_key) != (server.server_id, server.registration_key):
        raise StatsError('target_changed', 409)
    nodes = targets(current)
    if [node.ip for node in nodes] != expected:
        raise StatsError('target_changed', 409)
    return nodes


@contextmanager
def locked_targets(server: Server, expected: list[str]) -> Iterator[list[Server]]:
    nodes = require_targets(server, expected)
    with lock_servers(nodes):
        # Access and topology may have changed while waiting for a lock.
        yield require_targets(server, expected)


def record_state(record):
    return [record.id, record.config] if record is not None else None


def section_record(node, section_type, section_name, remote_path):
    try:
        return add_sql.get_section(node.server_id, section_type, section_name, config_path=remote_path)
    except RoxywiResourceNotFound:
        return None


def _endpoint_host(value, *, allow_dns=False):
    if not isinstance(value, str):
        raise ValueError('Missing endpoint')
    try:
        return ip_address(value.strip('[]'))
    except ValueError:
        if not allow_dns or not re.fullmatch(
                r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.?',
                value, re.IGNORECASE):
            raise
        # DNS names are case insensitive, but a terminal dot is significant for
        # resolver search behavior. Do not equate distinct declarations.
        return value.lower()


def endpoint(value, *, allow_dns=False):
    if not isinstance(value, str):
        raise ValueError('Missing endpoint')
    host, sep, port = value.rpartition(':')
    if not sep or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError('Invalid endpoint')
    return _endpoint_host(host, allow_dns=allow_dns), int(port)


def managed_server_option(record, name, declared, observed, option, value):
    """Match the configuration to the runtime endpoint and optional managed form."""
    allow_dns = option == 'maxconn'
    try:
        declared_host, declared_port = endpoint(declared, allow_dns=allow_dns)
        observed_host, observed_port = endpoint(observed)
        # HAProxy Stats reports the resolved IP for a DNS server. Check the
        # port and retain that runtime address in the per-node recheck. For a
        # literal declaration we can additionally prove exact IP equality.
        if declared_port != observed_port or (not isinstance(declared_host, str) and declared_host != observed_host):
            raise ValueError('Configuration endpoint differs from runtime')
        if record is None:
            return None
        data = deepcopy(record.config)
        if data.get('servers_template') not in (None, 'None'):
            raise ValueError('Unsupported managed server template')
        matches = [item for item in data.get('backend_servers') or []
                   if (item.get('name') or item['server']) == name]
        if len(matches) != 1:
            raise ValueError('Ambiguous managed server')
        item = matches[0]
        if (_endpoint_host(item['server'], allow_dns=allow_dns), int(item['port'])) != (declared_host, declared_port):
            raise ValueError('Managed server endpoint differs')
    except (ValueError, KeyError, TypeError) as exc:
        raise StatsError('server_section_mismatch', 409) from exc
    item[option] = value
    return data


def _approval_binding(server, body, entries):
    return hashlib.sha256(json.dumps([
        g.user_params['user_id'], g.user_params['group_id'],
        server.server_id, server.registration_key, body['action'], body['row_key'],
        body['pid'], body['uptime'],
        [[e['node'].server_id, e['node'].registration_key, e['node'].ip] for e in entries],
    ], separators=(',', ':')).encode()).hexdigest()


def issue_confirmation(server, body, entries, revision):
    now = int(time.time())
    token = secrets.token_hex(32)
    model = StatsConfigConfirmation
    model.delete().where(model.expires_at <= now).execute()
    model.create(token_hash=hashlib.sha256(token.encode()).hexdigest(),
                 user_id=g.user_params['user_id'], binding=_approval_binding(server, body, entries),
                 revision=revision, expires_at=now + 300,
                 processes=[[e['snapshot']['info']['Pid'], e['snapshot']['info']['Uptime_sec']] for e in entries])
    return token


def check_confirmation(server, body, entries, revision):
    model = StatsConfigConfirmation
    token_hash = hashlib.sha256(body['revision'].encode()).hexdigest()
    approval = model.get_or_none(
        (model.token_hash == token_hash) & (model.user_id == g.user_params['user_id']) &
        (model.binding == _approval_binding(server, body, entries)) &
        (model.revision == revision) & (model.expires_at > int(time.time())))
    if approval is None or len(approval.processes) != len(entries):
        raise StatsError('target_changed', 409)
    for entry, (pid, uptime) in zip(entries, approval.processes):
        check_process(entry['snapshot'], pid, uptime)
    return approval


def consume_confirmation(approval):
    """The conditional delete commits once across workers/DB connections."""
    model = StatsConfigConfirmation
    if not model.delete().where(
        (model.token_hash == approval.token_hash) & (model.user_id == approval.user_id) &
        (model.binding == approval.binding) & (model.revision == approval.revision) &
        (model.expires_at > int(time.time()))
    ).execute():
        raise StatsError('target_changed', 409)


def node_binding(node, port):
    settings = container_settings.settings_snapshot(node.server_id, 'haproxy')
    return [node.group_id, node.cred_id, node.port, node.ssh_host_key, port,
            settings.get('dockerized'), container_settings.runtime(node.server_id, 'haproxy', settings=settings),
            container_settings.name(node.server_id, 'haproxy', settings=settings)]


def recheck_server_entry(previous, current):
    """Common per-node checks for the two server-level numeric operations."""
    old_node, new_node = previous['node'], current['node']
    old_info = previous['snapshot']['info']
    check_process(current['snapshot'], old_info['Pid'], old_info['Uptime_sec'])
    if ((old_node.server_id, old_node.registration_key) != (new_node.server_id, new_node.registration_key)
            or current['digest'] != previous['digest']
            or current['remote_path'] != previous['remote_path']
            or current.get('binding') != previous.get('binding')
            or current['row']['key'] != previous['row']['key']
            or current['row']['address'] != previous['row']['address']
            or record_state(current['record']) != record_state(previous['record'])):
        raise StatsError('target_changed', 409)


def check_process(snapshot: dict, pid: int, uptime: int) -> None:
    if snapshot['info']['Pid'] != pid or snapshot['info']['Uptime_sec'] < uptime:
        raise StatsError('target_changed', 409)


@contextmanager
def prepared_configs(
    nodes: list[Server], prepare: Callable[[Server, list[Path], dict | None], dict],
) -> Iterator[tuple[list[dict], list[Path]]]:
    """Prepare each node and clean up files not handed over to version storage."""
    entries, paths = [], []
    try:
        for node in nodes:
            entries.append(prepare(node, paths, entries[-1] if entries else None))
        yield entries, paths
    finally:
        for path in paths:
            path.unlink(missing_ok=True)


def download_config(node: Server, remote_path: str, paths: list[Path]) -> dict:
    path = Path(config_common.generate_config_path('haproxy', node.ip))
    paths.append(path)
    config.get_config(node.ip, str(path), config_file_name=remote_path)
    content = path.read_bytes()
    return {
        'node': node,
        'path': path,
        'remote_path': remote_path,
        'content': content,
        'digest': hashlib.sha256(content).hexdigest(),
    }


def validate_candidates(
    server: Server, expected_targets: list[str], entries: list[dict], *,
    refresh: Callable[[dict], dict], invalid_code: str,
) -> None:
    """Validate every candidate and recheck runtime/topology before the first write."""
    try:
        for entry in entries:
            config.validate_candidate_config(entry['node'].ip, str(entry['path']), 'haproxy',
                                             config_file_name=entry['remote_path'])
    except Exception as exc:
        safe_error_message(exc)
        raise StatsError(invalid_code, 409) from exc
    for entry in entries:
        before = entry['snapshot']['info']
        check_process(refresh(entry), before['Pid'], before['Uptime_sec'])
    require_targets(server, expected_targets)


def save_config(entry: dict, paths: list[Path], *, action: str = 'save', message: str, before_write) -> None:
    # The save/version workflow takes ownership of this node's candidate file.
    paths.remove(entry['path'])
    config.upload_and_restart(entry['node'].ip, str(entry['path']), action, 'haproxy',
                              config_file_name=entry['remote_path'], expected_sha256=entry['digest'],
                              version_message=message, before_config_write=before_write)


def require_current_nodes(server, expected_targets, entries):
    current = require_targets(server, expected_targets)
    approved = [entry['node'] for entry in entries]
    if [(node.ip, node.server_id, node.registration_key) for node in current] != [
            (node.ip, node.server_id, node.registration_key) for node in approved]:
        raise StatsError('target_changed', 409)
    for node, entry in zip(current, entries):
        if 'binding' in entry:
            port = sql.get_setting('haproxy_sock_port', group_id=node.group_id)
            if node_binding(node, port) != entry['binding']:
                raise StatsError('target_changed', 409)


def apply_changes(
    entries: list[dict], paths: list[Path], *,
    server: Server, expected_targets: list[str],
    apply_runtime: Callable[[dict, Callable[[], None]], str] | None,
    recheck: Callable[[dict], None] | None = None,
    save_settings: Callable[[dict], None], error_type: type[ChangeError],
    action: str = 'save', report_settings: bool = False,
) -> list[dict[str, str]]:
    """Apply, persist and report each node, stopping at the first uncertain result."""
    results = [{'server': entry['node'].ip, 'runtime': 'pending', 'config': 'pending'} for entry in entries]
    if report_settings:
        for result in results:
            result['settings'] = 'pending'
    for entry, result in zip(entries, results):
        node, message = entry['node'], entry['message']
        def check_targets():
            require_current_nodes(server, expected_targets, entries)

        def before_runtime_write():
            check_targets()
            result['runtime'] = 'unknown'

        def before_config_write():
            # The config workflow may perform more remote reads and stage a
            # candidate before applying it. A rejected guard means the live
            # file was not written, even if a temporary upload exists.
            result['config'] = 'pending'
            check_targets()
            result['config'] = 'unknown'

        try:
            check_targets()
            if recheck is not None:
                recheck(entry)
            if apply_runtime is not None:
                # The callback must invoke the guard after its final remote read
                # and before issuing the command. A rejected guard leaves runtime pending.
                response = apply_runtime(entry, before_runtime_write)
                response = response.strip()
                if response:
                    result['runtime'] = 'failed'
                    raise StatsError('action_permissions' if response.startswith('Permission denied') else 'command_rejected')
                result['runtime'] = 'applied'
            # A node can leave while the runtime command or readback is in progress.
            before_config_write()
            if apply_runtime is None:
                result['runtime'] = 'unknown'
            save_config(entry, paths, action=action, message=message, before_write=before_config_write)
            # For deletion, runtime application is confirmed by the successful reload.
            result['config'] = 'saved'
            result['runtime'] = 'applied'
            try:
                check_targets()
                save_settings(entry)
            except Exception as exc:
                raise error_type(error_type.settings_code, results) from exc
            if report_settings:
                result['settings'] = 'saved'
            common.logging(node.ip, entry.get('success_message', message), keep_history=1, service='haproxy')
        except Exception as exc:
            safe_error_message(exc)
            status = ', '.join(f'{key}={value}' for key, value in result.items() if key != 'server')
            common.logging(node.ip, f'{message}; {status}', keep_history=1, service='haproxy')
            # Neither retries nor rollback can safely undo an unconfirmed write.
            if isinstance(exc, error_type):
                raise
            if isinstance(exc, StatsError) and all(n['runtime'] == n['config'] == 'pending' for n in results):
                raise
            raise error_type(error_type.incomplete_code, results) from exc
    return results
