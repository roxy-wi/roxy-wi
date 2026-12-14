"""Per-server Runtime API transport for native HAProxy installations."""
import re
from dataclasses import dataclass

from app.modules.db import service as service_sql
from app.modules.pacemaker.remote import Remote, RemoteError


READ_SOCKET = '/run/haproxy/stats-read.sock'
ADMIN_SOCKET = '/var/run/haproxy.sock'
FIELDS = ('runtime_transport', 'runtime_read_socket', 'runtime_admin_socket', 'runtime_read_cred')


def _validated_path(value):
    # These addresses are passed to socat, including for privileged operations.
    if not isinstance(value, str) or not re.fullmatch(
            r'/(?:var/)?run/haproxy(?:/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)?\.sock', value
    ) or len(value) > 107:
        raise ValueError('Use a HAProxy .sock path under /run or /var/run')
    return value


@dataclass(frozen=True)
class Sockets:
    read: str
    admin: str
    read_cred: int | None


def validate(settings):
    transport = settings.get('runtime_transport', 'tcp')
    if transport not in ('tcp', 'ssh'):
        raise ValueError('Invalid Runtime API transport')
    read = _validated_path(settings.get('runtime_read_socket', READ_SOCKET))
    admin = _validated_path(settings.get('runtime_admin_socket', ADMIN_SOCKET))
    if read.removeprefix('/var') == admin.removeprefix('/var'):
        raise ValueError('Choose distinct read and admin sockets')
    cred = settings.get('runtime_read_cred', '')
    if cred and not re.fullmatch(r'[1-9][0-9]{0,9}', cred):
        raise ValueError('Invalid monitoring credential')
    if transport == 'tcp':
        return None
    if settings.get('dockerized') == '1':
        raise ValueError('SSH sockets require native HAProxy')
    return Sockets(read, admin, int(cred) if cred else None)


def sockets(server_id):
    rows = service_sql.select_service_settings(server_id, 'haproxy')
    if rows is None:
        raise OSError('Cannot determine HAProxy Runtime API transport')
    settings = {row.setting: row.value for row in rows}
    try:
        return validate(settings)
    except ValueError as exc:
        raise OSError('Invalid HAProxy Runtime API settings') from exc


def execute(node, paths, command, *, timeout=5, response_limit=2 * 1024 * 1024, payload=None):
    """Send exactly one CLI command. Never replay a possibly committed write."""
    if (payload is not None or not command or any(c in command for c in '\0\r\n;')
            or '<<' in command or response_limit < 1 or timeout <= 0):
        raise ValueError('Invalid SSH Runtime API request')
    read = command in ('show info', 'show stat')
    path = paths.read if read else paths.admin
    try:
        response = Remote(node).run(
            ['socat', 'stdio', 'UNIX-CONNECT:' + path], data=command + '\n',
            sudo=not read, cred_id=paths.read_cred if read else None, timeout=timeout,
        )
    except TimeoutError:
        raise
    except RemoteError as exc:
        if 'timed out' in str(exc):
            raise TimeoutError('Runtime API timed out') from exc
        if 'size limit' in str(exc):
            raise
        raise OSError('HAProxy SSH command failed') from exc
    except Exception as exc:
        raise OSError('HAProxy SSH connection failed') from exc
    # Successful HAProxy writes still return a line terminator.
    if not response:
        raise OSError('No HAProxy acknowledgement')
    if len(response.encode()) > response_limit:
        raise RuntimeError('HAProxy Runtime API response is too large')
    return response
