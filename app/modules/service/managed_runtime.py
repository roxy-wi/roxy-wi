"""Use the selected HAProxy/proxy namespace for managed-container operations."""
import base64
import json
from pathlib import Path
import requests

from flask import g, has_request_context

from app.modules.connectors import containers
from app.modules.db.db_model import Server
from app.modules.db import service as service_sql
from app.modules.pacemaker.remote import Remote
from app.modules.service import container_settings, haproxy_runtime


HTTP_STATS_LIMIT = 1024 * 1024


class InvalidStatsResponse(ValueError):
    """The bounded container HTTP response cannot be interpreted."""


HTTP_PROBE = '''import base64,json,sys
from urllib.error import HTTPError
from urllib.request import build_opener,HTTPRedirectHandler,ProxyHandler,Request
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
data=json.load(sys.stdin)
request=Request('http://127.0.0.1:'+str(int(data['port']))+'/'+data['path'].lstrip('/'),
    headers={'Authorization':'Basic '+base64.b64encode((data['user']+':'+data['password']).encode()).decode()})
try:
    with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=5) as response:
        status=response.status
        value=response.read(1024*1024+1) if status==200 else b''
except HTTPError as error:
    # urllib raises for HTTP errors and refused redirects; they still have
    # an HTTP status. Never return the error page or follow its Location.
    with error:
        status=error.code
        value=b''
print(json.dumps({'status':status,'body':base64.b64encode(value).decode('ascii')}),end='')
'''


def managed_server(address):
    query = Server.select().where(Server.ip == str(address).strip('[]'))
    if has_request_context() and getattr(g, 'user_params', None) and int(g.user_params.get('role', 4)) != 1:
        query = query.where(Server.group_id == str(g.user_params['group_id']))
    matches = list(query.limit(2))
    if len(matches) != 1:
        raise ValueError('Select one registered server in the current group')
    return matches[0]


def namespace_probe(server, service, source, payload, *, timeout=20, settings=None):
    if settings is None:
        settings = container_settings.settings_snapshot(server.server_id, service)
    data = dict(runtime=container_settings.runtime(server.server_id, service, settings=settings),
                name=container_settings.name(server.server_id, service, settings=settings), payload=payload)
    script = containers.embedded() + ('import json,sys\ndata=json.load(sys.stdin)\n'
        'print(module.in_network(data["runtime"],data["name"],'+repr(source)+',data["payload"]),end="")\n')
    return Remote(server).run(['python3', '-c', script], data=json.dumps(data), timeout=timeout)


def unix_socket_command(run, address, command, *, timeout=10, sudo=True, idle_timeout=None):
    """Send one CLI request on stdin, without interpolating it into the SSH command."""
    options = ['-T', str(idle_timeout)] if idle_timeout else []
    return run(['socat', *options, 'stdio', address], data=command + '\n', timeout=timeout, sudo=sudo)


def execute_runtime_command(server, port, command, *, binding_settings=None, **options):
    node = managed_server(server)
    settings = (container_settings.settings_snapshot(node.server_id, 'haproxy')
                if binding_settings is None else binding_settings)
    if settings.get('dockerized') != '1':
        return haproxy_runtime.execute_runtime_command(server, port, command, **options)
    # Validate the same protocol envelope before crossing SSH. Private payloads
    # are handled by the separate certificate transport, never this stats path.
    if options.get('payload') is not None or not command or any(c in command for c in '\x00\r\n') or not 1 <= int(port) <= 65535:
        raise ValueError('Invalid managed Runtime API request')
    source = Path(haproxy_runtime.__file__).read_text() + '\nimport json,sys\nprint(execute_runtime_command(**json.load(sys.stdin)),end="")\n'
    data = dict(server='127.0.0.1', port=int(port), command=command, timeout=min(float(options.get('timeout', 5)), 10),
                response_limit=min(int(options.get('response_limit', 1024*1024)), 1024*1024))
    return namespace_probe(node, 'haproxy', source, data, settings=settings)


def http_stats(server, service, port, path, user, password):
    if service not in ('nginx', 'apache') or not 1 <= int(port) <= 65535 or any(c in path for c in '\x00\r\n'):
        raise ValueError('Invalid proxy statistics request')
    return namespace_probe(server, service, HTTP_PROBE, dict(port=int(port), path=path, user=user, password=password))


def statistics_response(address, service, port, path, user, password):
    server = managed_server(address)
    if service_sql.select_service_setting(server.server_id, service, 'dockerized') != '1':
        address = '[' + server.ip + ']' if ':' in server.ip else server.ip
        return requests.get('http://' + str(address) + ':' + str(int(port)) + '/' + path.lstrip('/'),
                            auth=(user, password), timeout=5, allow_redirects=False)
    raw = http_stats(server, service, port, path, user, password)
    try:
        data = json.loads(raw)
        status, encoded = data['status'], data['body']
        if (type(status) is not int or not 100 <= status <= 599
                or not isinstance(encoded, str) or len(encoded) > 4 * ((HTTP_STATS_LIMIT + 3) // 3)):
            raise ValueError('Invalid response envelope')
        content = base64.b64decode(encoded, validate=True)
        if len(content) > HTTP_STATS_LIMIT or (status != 200 and content):
            raise ValueError('Invalid response body')
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidStatsResponse('Invalid container statistics response') from exc
    response = requests.Response()
    response.status_code, response.encoding = status, 'utf-8'
    response._content = content
    return response
