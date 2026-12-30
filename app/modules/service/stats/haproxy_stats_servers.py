"""Persistent backend membership edits from a fresh Stats/configuration snapshot."""

from functools import partial
from ipaddress import ip_address
from copy import deepcopy
import hashlib
import json
import re

from app.modules.config import haproxy_files, runtime
from app.modules.db import add as add_sql, sql
from app.modules.roxywi import common
from app.modules.roxywi.exception import RoxywiResourceNotFound
from app.modules.service.haproxy import haproxy_line_tokens
from app.modules.service.stats.haproxy_stats import StatsError, collect_stats
from app.modules.service.stats import haproxy_stats_config as stats_config


NAME = re.compile(r'[A-Za-z0-9_.:-]{1,255}')


class ServerEditError(stats_config.ChangeError):
    incomplete_code = 'server_incomplete'
    settings_code = 'server_section_sync_failed'


def _snapshot(node, body, identity=None, selected=False):
    port = sql.get_setting('haproxy_sock_port', group_id=node.group_id)
    snapshot = collect_stats(node.ip, port)
    if selected:
        stats_config.check_process(snapshot, body['pid'], body['uptime'])
    kind = 'backend' if body['action'] == 'add' else 'server'
    matches = [row for row in snapshot['rows'] if row['kind'] == kind and (
        row['key'] == body['row_key'] if identity is None else (row['proxy'], row['name']) == identity)]
    if len(matches) != 1 or any(not NAME.fullmatch(matches[0][key]) for key in ('proxy', 'name')):
        raise StatsError('target_changed', 409)
    return snapshot, matches[0], port


def _address(value):
    if not isinstance(value, str):
        raise StatsError('server_config_target', 409)
    host, separator, port = value.rpartition(':')
    host = host.strip('[]')
    if not separator or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise StatsError('server_config_target', 409)
    # DNS entries can be shown; changing them requires an explicit IP in the form.
    return {'address': host, 'port': int(port)}


def _prepare(node, paths, previous, *, body):
    row = previous['row'] if previous else None
    identity = (row['proxy'], row['name']) if row else None
    snapshot, row, port = _snapshot(node, body, identity, selected=previous is None)
    multi = haproxy_files.multiple_files_enabled(node.server_id)
    if body['action'] == 'weight':
        discovery = haproxy_files.discover_sources(node.ip, node.server_id, refresh=True)
        if (discovery['state'] == 'error' or not discovery['verified_running']
                or (not multi and discovery['files'] != [haproxy_files.resolve_path()])):
            raise StatsError('server_config_target', 409)
        remote_paths = discovery['files']
    elif multi:
        discovery = haproxy_files.discover_sources(node.ip, node.server_id)
        if discovery['state'] == 'error':
            raise StatsError('server_config_target', 409)
        remote_paths = discovery['files']
    else:
        remote_paths = [haproxy_files.resolve_path()]
    found, sources, source_digests = [], [], []
    for remote_path in dict.fromkeys(remote_paths):
        entry = stats_config.download_config(node, remote_path, paths)
        source_digests.append((remote_path, entry['digest']))
        try:
            lines = entry['content'].decode('utf-8').splitlines(keepends=True)
        except UnicodeDecodeError as exc:
            raise StatsError('server_config_target', 409) from exc
        sources.append(lines)
        try:
            section = runtime.find_section(lines, ('backend', 'listen'), row['proxy'], required=False)
        except RuntimeError as exc:
            raise StatsError('server_config_target', 409) from exc
        if section is not None:
            section = (*section, haproxy_line_tokens(lines[section[0]])[0])
            entry['lines'] = lines
            entry['section'] = section
            found.append(entry)
    if len(found) != 1:
        raise StatsError('server_config_target', 409)
    entry = found[0]
    try:
        record = add_sql.get_section(node.server_id, entry['section'][2], row['proxy'],
                                     config_path=entry['remote_path'])
    except RoxywiResourceNotFound:
        record = None
    try:
        if body['action'] != 'add':
            runtime.server_line(entry['lines'], entry['section'], row['name'])
        else:
            entry['defaults'] = runtime.server_default_options(sources, row['proxy'])
    except RuntimeError as exc:
        raise StatsError('server_config_target', 409) from exc
    entry['snapshot'] = snapshot
    entry['row'] = row
    entry['port'] = port
    entry['record'] = record
    entry['source_digests'] = source_digests
    if body['action'] == 'weight':
        # Runtime weights persisted in a state file can override a changed config.
        # Do not silently modify that separate, operator-managed state source.
        try:
            loading = runtime.server_state_loading(sources, row['proxy'])
        except RuntimeError as exc:
            raise StatsError('server_weight_state_file', 409) from exc
        if loading != 'none':
            raise StatsError('server_weight_state_file', 409)
        version = re.match(r'^(\d+)\.(\d+)', snapshot['info']['Version'])
        if not version or tuple(map(int, version.groups())) < (2, 8):
            raise StatsError('server_weight_version', 409)
        _index, line = runtime.server_line(entry['lines'], entry['section'], row['name'])
        try:
            _options, _comment, configured = runtime.server_weight_options(line)
        except RuntimeError as exc:
            raise StatsError('server_config_target', 409) from exc
        # Restrict the persistent path to an unambiguous literal IP address.
        # DNS and dynamically assigned identities need additional mapping evidence.
        try:
            declared = _address(line[4])
            actual = _address(row['address'])
            if ip_address(declared['address']) != ip_address(actual['address']) or declared['port'] != actual['port']:
                raise ValueError('Runtime address differs')
        except (TypeError, ValueError, StatsError) as exc:
            raise StatsError('server_config_target', 409) from exc
        entry['declared_endpoint'] = line[4]
        stats_config.managed_server_option(record, row['name'], line[4], row['address'], 'weight', configured)
        current_weight, initial = _read_weight(entry)
        entry['weight'] = dict(config=configured, runtime=current_weight, initial=initial)
        entry['binding'] = stats_config.node_binding(node, port)
        # Re-read process identity after get weight; do not combine generations.
        current, current_row, _port = _snapshot(node, body, (row['proxy'], row['name']))
        stats_config.check_process(current, snapshot['info']['Pid'], snapshot['info']['Uptime_sec'])
        if current_row['key'] != row['key'] or current_row['address'] != row['address']:
            raise StatsError('target_changed', 409)
    return entry


def _read_weight(entry):
    row = entry['row']
    try:
        response = runtime.execute_runtime_command(entry['node'].ip, entry['port'],
                                                   f"get weight {row['proxy']}/{row['name']}")
    except (OSError, RuntimeError) as exc:
        raise StatsError('runtime_unavailable', 503) from exc
    match = re.fullmatch(r'(\d+) \(initial (\d+)\)', response.strip())
    if not match or any(not 0 <= int(v) <= 256 for v in match.groups()):
        raise StatsError('server_weight_unobservable', 409)
    return int(match[1]), int(match[2])


def _revision(entries):
    return hashlib.sha256(json.dumps([
        [entry['node'].ip, entry['remote_path'], entry['source_digests'], entry['snapshot']['info']['Pid'],
         stats_config.record_state(entry['record']), entry['node'].registration_key,
         entry['row']['key'], entry['row']['address'], entry.get('weight'), entry.get('binding')] for entry in entries
    ], sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def describe(server, body):
    with stats_config.prepared_configs(stats_config.targets(server), partial(_prepare, body=body)) as (entries, _paths):
        entry = entries[0]
        value = {'name': '', 'address': '', 'port': 80, 'check': True, 'check_port': 80}
        if body['action'] == 'edit':
            _index, match = runtime.server_line(entry['lines'], entry['section'], entry['row']['name'])
            value = _address(match.group(4))
        if body['action'] == 'weight':
            value = entry['weight']['runtime']
        revision = _revision(entries)
        if body['action'] == 'weight':
            revision = stats_config.issue_confirmation(server, body, entries, revision)
        return {'revision': revision, 'value': value,
                'targets': [{'ip': e['node'].ip, 'hostname': e['node'].hostname,
                             **({'weight': e['weight']} if body['action'] == 'weight' else {})} for e in entries]}


def _settings(entry, action, value):
    record, old_name = entry['record'], entry['row']['name']
    if record is None:
        return None
    if action == 'weight':
        return stats_config.managed_server_option(record, old_name, entry['declared_endpoint'],
                                                  entry['row']['address'], 'weight', value)
    updated = deepcopy(record.config)
    if updated.get('servers_template') not in (None, 'None'):
        raise StatsError('server_section_mismatch', 409)
    servers = updated.get('backend_servers') or []
    updated['backend_servers'] = servers
    matches = [item for item in servers if (item.get('name') or item['server']) == old_name]
    if action == 'add':
        if any((item.get('name') or item['server']) == value['name'] for item in servers):
            raise StatsError('server_exists', 409)
        servers.append({'server': value['address'], 'name': value['name'], 'port': value['port'],
                        'port_check': value['check_port'], 'check_enabled': value['check'],
                        'maxconn': 0, 'backup': False, 'send_proxy': False})
    else:
        if len(matches) != 1:
            raise StatsError('server_section_mismatch', 409)
        if action == 'delete':
            servers.remove(matches[0])
        else:
            matches[0]['server'] = value['address']
            matches[0]['port'] = value['port']
            matches[0]['name'] = old_name
    return updated


def _prepare_change(entry, body):
    action, value = body['action'], body['value']
    entry['settings'] = _settings(entry, action, value)
    path, backend, name = str(entry['path']), entry['row']['proxy'], entry['row']['name']
    if action == 'delete':
        runtime.delete_server(path, backend, name)
    elif action == 'weight':
        runtime.set_server_weight(path, backend, name, value)
    elif action == 'edit':
        runtime.replace_server_address(path, backend, name, value['address'], value['port'])
    else:
        if any(row['kind'] == 'server' and row['proxy'] == backend and row['name'] == value['name']
               for row in entry['snapshot']['rows']):
            raise StatsError('server_exists', 409)
        section_config = entry['record'].config if entry['record'] else {}
        options = 'check' if value['check'] else 'no-check'
        checks = section_config.get('servers_check')
        if value['check'] and isinstance(checks, dict) and checks.get('check_enabled'):
            options += f" inter {checks['inter']} rise {checks['rise']} fall {checks['fall']}"
        ssl = section_config.get('ssl')
        if isinstance(ssl, dict) and section_config.get('mode') == 'http':
            options += f" ssl verify {'required' if ssl.get('ssl_check_backend') else 'none'}"
        entry['options'] = f"port {value['check_port']} {options} maxconn 0"
        endpoint = runtime.server_endpoint(value['address'], value['port'])
        runtime.insert_server(path, backend, f"server {value['name']} {endpoint} {entry['options']}")
        # Dynamic servers do not inherit default-server. Pass those options explicitly.
        # no-check is config-only; dynamic checks remain inactive unless enabled below.
        runtime_options = entry['options'] if value['check'] else entry['options'].replace(' no-check ', ' ', 1)
        entry['options'] = f"{entry['defaults']} {runtime_options}".strip()

    name = value['name'] if action == 'add' else name
    entry['message'] = f'HAProxy Stats: {action} server {backend}/{name}'
    if action == 'weight':
        entry['message'] += f' {value}'


def _recheck_weight(entry, *, body):
    node = entry['node']
    current = common.require_server_access(node.ip)
    if current.registration_key != node.registration_key or current.server_id != node.server_id:
        raise StatsError('target_changed', 409)
    with stats_config.prepared_configs([current], lambda n, paths, _previous: _prepare(n, paths, entry, body=body)) as (fresh_entries, _paths):
        if _revision(fresh_entries) != _revision([entry]):
            raise StatsError('target_changed', 409)
        stats_config.recheck_server_entry(entry, fresh_entries[0])


def _apply_runtime(entry, before_write, *, body) -> str:
    node, row, value = entry['node'], entry['row'], body['value']
    if body['action'] == 'add':
        before_write()
        runtime.add_server(node.ip, row['proxy'], value['name'], value['address'], value['port'],
                           value['check'], value['check_port'], sock_port=entry['port'], options=entry['options'])
    elif body['action'] == 'weight':
        # Only send an explicit, bounded value to the server-derived target.
        before, fresh, _port = _snapshot(node, body, (row['proxy'], row['name']))
        stats_config.check_process(before, entry['snapshot']['info']['Pid'], entry['snapshot']['info']['Uptime_sec'])
        if fresh['key'] != row['key'] or fresh['address'] != row['address'] or _read_weight(entry) != (entry['weight']['runtime'], entry['weight']['initial']):
            raise StatsError('target_changed', 409)
        before_write()
        response = runtime.execute_runtime_command(node.ip, entry['port'], f"set server {row['proxy']}/{row['name']} weight {value}")
        if response.strip():
            return response
        after, fresh, _port = _snapshot(node, body, (row['proxy'], row['name']))
        stats_config.check_process(after, before['info']['Pid'], before['info']['Uptime_sec'])
        if fresh['key'] != row['key'] or fresh['address'] != row['address'] or _read_weight(entry)[0] != value:
            raise StatsError('server_weight_unobservable', 502)
    else:
        before_write()
        runtime.change_ip_and_port(node.ip, row['proxy'], row['name'], value['address'], value['port'],
                                   sock_port=entry['port'])
    # Runtime helpers have already validated HAProxy's textual success replies.
    return ''


def _save_settings(entry) -> None:
    add_sql.update_haproxy_server_settings(entry['record'], entry['settings'],
        server_id=entry['node'].server_id, section_type=entry['section'][2],
        section_name=entry['row']['proxy'], config_path=entry['remote_path'])


def change(server, body) -> list[dict[str, str]]:
    with stats_config.locked_targets(server, body['targets']) as nodes:
        with stats_config.prepared_configs(nodes, partial(_prepare, body=body)) as (entries, paths):
            if body['action'] == 'weight':
                approval = stats_config.check_confirmation(server, body, entries, _revision(entries))
            elif _revision(entries) != body['revision']:
                raise StatsError('target_changed', 409)
            for entry in entries:
                try:
                    _prepare_change(entry, body)
                except RuntimeError as exc:
                    raise StatsError('server_config_target', 409) from exc
            row = entries[0]['row']
            stats_config.validate_candidates(server, body['targets'], entries,
                refresh=lambda entry: _snapshot(entry['node'], body, (row['proxy'], row['name']))[0],
                invalid_code='server_config_invalid')
            if body['action'] == 'weight':
                # Re-read the whole configuration and live weight after validation;
                # avoid a runtime write if someone changed any approved input.
                with stats_config.prepared_configs(nodes, partial(_prepare, body=body)) as (fresh, _scratch):
                    stats_config.check_confirmation(server, body, fresh, _revision(fresh))
                    for old, new in zip(entries, fresh):
                        info = old['snapshot']['info']
                        stats_config.check_process(new['snapshot'], info['Pid'], info['Uptime_sec'])
                stats_config.consume_confirmation(approval)
            return stats_config.apply_changes(entries, paths, server=server, expected_targets=body['targets'],
                apply_runtime=None if body['action'] == 'delete' else partial(_apply_runtime, body=body),
                recheck=partial(_recheck_weight, body=body) if body['action'] == 'weight' else None,
                save_settings=_save_settings, error_type=ServerEditError, report_settings=True,
                action='reload' if body['action'] == 'delete' else 'save')
