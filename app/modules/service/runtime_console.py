"""HAProxy CLI requests and presentation for the interactive console."""

import csv
import io
import re

from app.modules.db import service as service_sql, sql
from app.modules.pacemaker.remote import Remote, RemoteError
from app.modules.roxywi import common as roxywi_common
from app.modules.service import managed_runtime


def console_verb(word):
    """Use the data-plane CLI, excluding HAProxy's developer debugger."""
    return re.fullmatch(r'[a-z][a-z0-9._-]*', word) is not None and word != 'debug'


class ConsoleError(Exception):
    def __init__(self, code, status, detail=''):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


def validate_command(command):
    """Accept a single CLI line, never a batch or a multiline payload."""
    if (not isinstance(command, str) or not command.strip() or len(command) > 4096
            or not command.isprintable() or ';' in command or '<<' in command
            or not console_verb(command.split()[0])):
        raise ConsoleError('invalid_command', 400)
    return command.strip()


def audit_action(command):
    """Keep operator actions identifiable without recording free-form values."""
    words = command.split()
    if re.fullmatch(r'(?:set server \S+ (?:state (?:ready|drain|maint)|(?:weight|maxconn) \d+%?)|'
                    r'(?:enable|disable) (?:frontend|server) \S+|set weight \S+ \d+%?)', command):
        return command
    if len(words) >= 2 and words[1] in {'acl', 'map', 'server', 'ssl', 'table', 'maxconn', 'weight', 'frontend'}:
        return ' '.join(words[:2])
    return words[0]


class Console:
    def __init__(self, address):
        self.node = managed_runtime.managed_server(address)
        if not self.node.haproxy:
            raise ConsoleError('unavailable', 404)
        self.container = service_sql.select_service_setting(self.node.server_id, 'haproxy', 'dockerized') == '1'

    def setting(self, name):
        return sql.get_setting(name, group_id=self.node.group_id)

    def send(self, command):
        """Send the CLI line as data in the selected instance's namespace."""
        # HAProxy reports CLI errors in-band, including when socat exits successfully.
        # This built-in changes only the feedback format of this socket session.
        wire = 'set severity-output number;' + command
        try:
            if self.container:
                output = managed_runtime.execute_runtime_command(
                    self.node.ip, int(self.setting('haproxy_sock_port')), wire,
                )
            else:
                from app.modules.service import native_runtime
                paths = native_runtime.sockets(self.node.server_id)
                address = 'UNIX-CONNECT:' + paths.admin if paths else self.setting('haproxy_sock')
                output = Remote(self.node).run(['socat', 'stdio', address], data=wire + '\n', timeout=10)
                if paths and not output:
                    raise OSError('No HAProxy acknowledgement')
        except Exception as exc:
            if isinstance(exc, TimeoutError) or isinstance(exc, RemoteError) and 'timed out' in str(exc):
                raise ConsoleError('timeout', 504) from exc
            if isinstance(exc, RuntimeError) and any(s in str(exc) for s in ('too large', 'size limit')):
                raise ConsoleError('too_large', 502) from exc
            raise ConsoleError('unavailable', 502) from exc
        # An empty CLI reply is terminated by a newline. Before HAProxy 1.8
        # the format command instead returns an unknown-command block.
        if output.startswith('\n'):
            output = output[1:]
        elif output.startswith('Unknown command') and '\n\n' in output:
            output = output.partition('\n\n')[2]
        first = output.lstrip().partition('\n')[0].strip()
        severity = re.match(r'^\[([0-7])\]:\s*(.*)', first)
        message = severity[2] if severity else first
        if message.lower().startswith('permission denied'):
            raise ConsoleError('denied', 403)
        if ((severity and int(severity[1]) <= 3)
                or message.lower().startswith(('unknown command', 'no such ', 'require ', 'expects ', 'invalid ',
                                               'usage:', 'error:', "can't ", 'unable to '))):
            raise ConsoleError('rejected', 422, message[:512])
        return output

    def execute(self, command):
        verb = command.split()[0]
        readonly = verb in ('show', 'get', 'help')
        try:
            output = self.send(command)
        except ConsoleError as exc:
            if not readonly and exc.code in ('unavailable', 'timeout', 'too_large'):
                raise ConsoleError('unknown_result', exc.status) from exc
            raise
        if not readonly:
            # Arguments can contain credentials, map values or session identifiers.
            roxywi_common.logging(
                self.node.ip, f'Runtime API: {audit_action(command)}', keep_history=1, service='haproxy',
            )
        return output


def help_commands(output):
    """Keep the CLI syntax for display and the literal prefix for completion."""
    commands = []
    for line in output.splitlines():
        parts = re.split(r':\s+', line.strip(), maxsplit=1)
        if len(parts) != 2:
            continue
        syntax = parts[0].rstrip()
        prefix = re.match(r'[a-z][a-z0-9_.-]*(?: [a-z][a-z0-9_.-]*)*', syntax)
        if prefix and console_verb(prefix[0].split()[0]):
            commands.append({'value': prefix[0], 'label': syntax})
    if not commands:
        raise ConsoleError('invalid_response', 502)
    return commands


def stats_table(output):
    header, _, body = output.lstrip().partition('\n')
    if not header.startswith('#'):
        return None
    try:
        columns = next(csv.reader([header[1:].strip().rstrip(',')], strict=True))
        if not {'pxname', 'svname', 'type'}.issubset(columns):
            return None
        rows = [row[:len(columns)] for row in csv.reader(io.StringIO(body), strict=True) if row]
    except (csv.Error, StopIteration):
        return None
    return columns, rows


def server_state_table(output):
    lines = output.strip().splitlines()
    if len(lines) < 2 or not lines[0].isdigit() or not lines[1].startswith('#'):
        return None
    columns = lines[1][1:].split()
    if not {'be_name', 'srv_name'}.issubset(columns):
        return None
    rows = [line.split() for line in lines[2:] if line.strip() and not line.startswith('#')]
    if any(len(row) != len(columns) for row in rows):
        return None
    return columns, rows


def suggestions(console, kind):
    if kind == 'commands':
        return help_commands(console.send('help'))
    if kind != 'objects':
        raise ConsoleError('invalid_command', 400)
    table = stats_table(console.send('show stat'))
    if table is None:
        raise ConsoleError('invalid_response', 502)
    objects = {'backend': set(), 'frontend': set(), 'server': set()}
    for row in table[1]:
        fields = dict(zip(table[0], row))
        proxy, name = fields.get('pxname'), fields.get('svname')
        if not proxy or not name:
            continue
        if fields.get('type') == '0':
            objects['frontend'].add(proxy)
        elif fields.get('type') == '1':
            objects['backend'].add(proxy)
        elif fields.get('type') == '2':
            objects['server'].add(f'{proxy}/{name}')
    return {kind: sorted(names) for kind, names in objects.items()}


def result_table(command, output):
    words = command.split()
    preferred = ()
    if words == ['show', 'info']:
        pairs = [line.partition(':') for line in output.splitlines() if line.strip()]
        table = ([], [[key, value.strip()] for key, _, value in pairs]) if all(p[1] for p in pairs) else None
    elif words[:3] == ['show', 'servers', 'state']:
        table = server_state_table(output)
        preferred = ('be_name', 'srv_name', 'srv_addr', 'srv_port', 'srv_op_state', 'srv_uweight')
    elif words[:2] == ['show', 'stat']:
        table = stats_table(output)
        preferred = ('pxname', 'svname', 'status', 'addr', 'weight', 'scur', 'qcur')
    else:
        return None
    if table is None or not output.strip():
        return None
    columns, rows = table
    preview = rows[:200]
    if preferred:
        selected = [(columns.index(key), key) for key in preferred if key in columns]
        if any(len(row) < len(columns) for row in preview):
            return None
        columns = [key for _, key in selected]
        preview = [[row[i] for i, _ in selected] for row in preview]
        if 'srv_op_state' in columns:
            i = columns.index('srv_op_state')
            states = {'0': 'DOWN', '1': 'STARTING', '2': 'UP', '3': 'STOPPING'}
            for row in preview:
                row[i] = states.get(row[i], row[i])
    return {'columns': columns, 'rows': preview, 'total': len(rows)}
