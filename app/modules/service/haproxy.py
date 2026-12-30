import os
import re
import shlex
import tempfile

import app.modules.config.config as config_mod
from app.modules.config.viewer import HAPROXY_SECTIONS
from app.modules.service import runtime_console


def haproxy_line_tokens(line: str) -> list[str]:
    """Split one HAProxy directive while respecting quotes and comments."""
    try:
        return shlex.split(line, comments=True, posix=True)
    except ValueError:
        return line.split('#', 1)[0].split()


def build_dependency_graph(config_text: str) -> dict:
    """Build a browser-friendly frontend -> backend -> server graph."""
    nodes = {}
    edges = []
    current_type = ''
    current_name = ''
    current_id = ''
    routes = []

    def unresolved(source: str, directive: str, line: int, reason: str) -> None:
        node = nodes[source]
        node['partial'] = True
        node['unresolved_routes'] = node.get('unresolved_routes', 0) + 1
        evidence = node.setdefault('unresolved_route_evidence', [])
        if len(evidence) < 16:
            # Expressions can contain map values or other private configuration.
            evidence.append({'directive': directive, 'reason': reason, 'line': line})

    def add_node(node_type: str, name: str, *, defined: bool = True, **data) -> str:
        node_id = f'{node_type}:{name}'
        node = nodes.setdefault(node_id, {
            'id': node_id,
            'type': node_type,
            'name': name,
            'defined': defined,
            'addresses': [],
        })
        node['defined'] = node.get('defined', False) or defined
        for key, value in data.items():
            if value not in (None, '', []):
                node[key] = value
        return node_id

    def add_addresses(node_id: str, values: list[str]) -> None:
        for value in values:
            if value and value not in nodes[node_id]['addresses']:
                nodes[node_id]['addresses'].append(value)

    def add_edge(source: str, target: str, edge_type: str, label: str = '', **data) -> None:
        edge = {
            'id': f'edge:{len(edges) + 1}',
            'source': source,
            'target': target,
            'type': edge_type,
            'label': label,
        }
        edge.update({key: value for key, value in data.items() if value not in (None, '')})
        edges.append(edge)

    for line_number, raw_line in enumerate(config_text.splitlines(), start=1):
        tokens = haproxy_line_tokens(raw_line.strip())
        if not tokens:
            continue

        directive = tokens[0].lower()
        if directive in HAPROXY_SECTIONS:
            # Other sections can also contain bind/server directives, but are
            # not part of the application-routing graph.
            if directive not in {'frontend', 'backend', 'listen'} or len(tokens) < 2:
                current_type = current_name = current_id = ''
                continue
            current_type = directive
            current_name = tokens[1]
            current_id = add_node(current_type, current_name)
            if current_type in {'frontend', 'listen'} and len(tokens) > 2:
                add_addresses(current_id, [tokens[2]])
            continue

        if not current_id:
            continue

        if directive == 'bind' and current_type in {'frontend', 'listen'} and len(tokens) > 1:
            add_addresses(current_id, [address.strip() for address in tokens[1].split(',')])
            continue

        if (
            current_type in {'frontend', 'listen'}
            and directive in {'default_backend', 'use_backend'}
        ):
            if len(tokens) < 2:
                unresolved(current_id, directive, line_number, 'missing-backend-target')
                continue
            backend_name = tokens[1]
            # HAProxy proxy names have this literal alphabet. In particular,
            # log-format/environment expressions must never become fake nodes.
            if not re.fullmatch(r'[A-Za-z0-9_.:-]+', backend_name):
                reason = 'dynamic-backend-expression' if '%' in backend_name or '$' in backend_name else 'invalid-backend-name'
                unresolved(current_id, directive, line_number, reason)
                continue
            backend_id = add_node('backend', backend_name, defined=False)
            routes.append((current_id, backend_id, directive, line_number))
            condition = ' '.join(tokens[2:])
            label = 'default' if directive == 'default_backend' else condition or 'rule'
            add_edge(
                current_id,
                backend_id,
                directive,
                label,
                condition=condition,
            )
            continue

        if (
            current_type in {'backend', 'listen'}
            and directive in {'server', 'server-template'}
            and len(tokens) > 2
        ):
            if directive == 'server-template' and len(tokens) > 3:
                server_name = f'{tokens[1]} [{tokens[2]}]'
                address = tokens[3]
            else:
                server_name = tokens[1]
                address = tokens[2]
            server_id = add_node(
                'server',
                f'{current_type}:{current_name}:{server_name}',
                display_name=server_name,
                address=address,
                template=directive == 'server-template',
            )
            add_edge(current_id, server_id, directive, address)

    # Resolve forward references only after every backend definition was read.
    for source, target, directive, line_number in routes:
        if not nodes[target]['defined']:
            unresolved(source, directive, line_number, 'undefined-backend')

    type_order = {'frontend': 0, 'listen': 1, 'backend': 2, 'server': 3}
    graph_nodes = sorted(
        nodes.values(),
        key=lambda node: (type_order.get(node['type'], 99), node.get('display_name', node['name']).lower()),
    )
    counts = {
        node_type: sum(1 for node in graph_nodes if node['type'] == node_type)
        for node_type in type_order
    }

    result = {
        'nodes': graph_nodes,
        'edges': edges,
        'counts': counts,
    }
    if any(node.get('partial') for node in graph_nodes):
        result['partial'] = True
    return result


def show_map(serv: str, group_id: int) -> dict:
    """Download the active HAProxy configuration and return its dependency graph."""
    del group_id  # Access is checked by the route; graph parsing is group-independent.
    descriptor, cfg = tempfile.mkstemp(prefix='roxy-wi-haproxy-map-', suffix='.cfg')
    os.close(descriptor)

    try:
        config_mod.get_config(serv, cfg, service='haproxy')
        with open(cfg, 'r', encoding='utf-8', errors='replace') as config_file:
            graph = build_dependency_graph(config_file.read())
        graph['server'] = serv
        graph['service'] = 'haproxy'
        return graph
    finally:
        try:
            os.remove(cfg)
        except FileNotFoundError:
            pass


def runtime_command(serv: str, enable: str, backend: str) -> str:
    """Keep the original plain-text response for form clients."""
    command = runtime_console.validate_command(f'{enable} {backend}')
    console = runtime_console.Console(serv)
    output = console.execute(command)
    if not console.container and enable != 'show':
        return f'You {enable} {backend} on HAProxy {serv}.\n{output}'
    return output
