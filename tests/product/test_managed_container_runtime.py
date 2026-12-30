import json
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from flask import g

from app.modules.db.db_model import ServiceSetting, Setting
from app.modules.pacemaker.remote import RemoteError
from app.modules.service import managed_runtime, container_settings
from tests.fixtures.proxy_stats import APACHE, NGINX


def bind():
    for setting,value in dict(dockerized='1',container_engine='podman',container_owner='proxy',container_name='rootless-proxy').items():
        ServiceSetting.create(server_id=11,service='haproxy',setting=setting,value=value)


def test_rootless_runtime_dispatch_uses_the_exact_owner_and_stdin_not_host_tcp(product,monkeypatch):
    bind();calls=[]
    class Remote:
        def __init__(self,server): assert server.server_id==11
        def run(self,args,**kwargs): calls.append((args,kwargs));return 'Version: test\n'
    monkeypatch.setattr(managed_runtime,'Remote',Remote)
    monkeypatch.setattr(managed_runtime.haproxy_runtime,'execute_runtime_command',lambda *_a,**_kw:pytest.fail('Rootless traffic used the host endpoint'))
    result=managed_runtime.execute_runtime_command(product.server.ip,1999,'show info')
    assert result=='Version: test\n'
    args,options=calls[0];data=json.loads(options['data'])
    assert data['runtime']==dict(engine='podman',owner='proxy',unit='')
    assert data['name']=='rootless-proxy' and data['payload']['command']=='show info'
    assert options['timeout']==20 and 'show info' not in ' '.join(args)


def test_container_http_credentials_are_not_exposed_in_process_arguments(product,monkeypatch):
    bind();calls=[]
    class Remote:
        def __init__(self,server): pass
        def run(self,args,**kw): calls.append((args,kw));return 'Active connections: 1\n'
    monkeypatch.setattr(managed_runtime,'Remote',Remote)
    result=managed_runtime.http_stats(product.server,'nginx',8080,'stats','stats-user','private-password')
    args,options=calls[0]
    assert 'private-password' not in ' '.join(args)
    assert json.loads(options['data'])['payload']['password']=='private-password'
    assert 'Active connections' in result


def test_managed_runtime_cannot_select_a_server_outside_the_active_group(app,product,monkeypatch):
    with app.test_request_context():
        g.user_params={'group_id':1}
        with pytest.raises(ValueError,match='current group'):
            managed_runtime.execute_runtime_command(product.other.ip,1999,'show info')


def test_master_worker_haproxy_reload_uses_usr2_instead_of_terminating_it_with_hup(product):
    for setting,value in dict(dockerized='1',container_engine='podman',container_owner='root',container_name='managed-proxy').items():
        ServiceSetting.create(server_id=11,service='haproxy',setting=setting,value=value)
    data=json.loads(shlex.split(container_settings.command(11,'haproxy',action='reload'))[-1])
    assert data['action']=='haproxy-reload' and data['container']=='managed-proxy'


def test_global_admin_retains_registered_cross_group_statistics_access(app, product, monkeypatch):
    calls = []
    monkeypatch.setattr(managed_runtime.requests, 'get', lambda url, **kwargs: calls.append((url, kwargs)) or 'response')
    with app.test_request_context():
        g.user_params = {'group_id': 1, 'role': 1}
        assert managed_runtime.statistics_response(product.other.ip, 'apache', 8080, '/server-status', 'user', 'secret') == 'response'
        with pytest.raises(ValueError, match='registered server'):
            managed_runtime.statistics_response('192.0.2.99', 'apache', 8080, '/', 'user', 'secret')
        g.user_params['role'] = 2
        with pytest.raises(ValueError, match='current group'):
            managed_runtime.statistics_response(product.other.ip, 'apache', 8080, '/', 'user', 'secret')
    assert len(calls) == 1 and calls[0][1]['allow_redirects'] is False


@pytest.mark.parametrize('service',['haproxy','apache'])
def test_stopped_container_has_a_real_stopped_status(product_client,product,monkeypatch,service):
    for setting,value in dict(dockerized='1',container_engine='podman',container_name='proxy').items():
        ServiceSetting.create(server_id=11,service=service,setting=setting,value=value)
    monkeypatch.setattr(managed_runtime,'execute_runtime_command',lambda *_:(_ for _ in ()).throw(ValueError('Container is not running')))
    monkeypatch.setattr(managed_runtime,'statistics_response',lambda *_:(_ for _ in ()).throw(RuntimeError('Container is not running')))
    monkeypatch.setattr(container_settings,'is_running',lambda *_:False)
    response=product_client.get(f'/service/{service}/11/status')
    assert response.status_code==200
    row=response.get_json()
    assert row['status']=='stopped' and row['Process']=='0' and not row.get('error')


@pytest.mark.parametrize('status,body,expected,code', [
    (401, b'private response', 502, 'stats_forbidden'),
    (403, b'private response', 502, 'stats_forbidden'),
    (404, b'private response', 502, 'not_configured'),
    (302, b'private response', 502, 'unavailable'),
    (503, b'private response', 502, 'unavailable'),
    (200, b'\xff', 502, 'invalid_response'),
    (200, b'x' * (1024 * 1024 + 1), 502, 'invalid_response'),
    (200, None, 200, None),
], ids=['unauthenticated', 'forbidden', 'missing', 'redirect', 'unavailable',
        'invalid-utf8', 'oversized', 'success'])
@pytest.mark.parametrize('service', ['nginx', 'apache'])
def test_container_stats_preserve_http_status_and_bounded_bytes(product_client, product, monkeypatch,
                                                           service, status, body, expected, code):
    product.server.apache = 1
    product.server.save()
    if body is None:
        body = NGINX if service == 'nginx' else APACHE
    paths = []
    envelopes = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            if status == 302:
                self.send_header('Location', '/unexpected-redirect')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        Setting.update(value=str(server.server_port)).where(
            Setting.param == f'{service}_stats_port', Setting.group_id == 1).execute()
        for setting, value in dict(dockerized='1', container_engine='podman',
                                   container_owner='proxy', container_name='rootless-proxy').items():
            ServiceSetting.create(server_id=11, service=service, setting=setting, value=value)

        def isolated_namespace(node, selected_service, source, payload, **_):
            assert node.server_id == 11 and selected_service == service
            # Run the actual remote stdlib probe with its real stdin protocol,
            # substituting only SSH/nsenter with a disposable loopback process.
            result = subprocess.run([sys.executable, '-c', source], input=json.dumps(payload),
                                    text=True, capture_output=True, timeout=10)
            if result.returncode:
                raise RemoteError('Cluster command failed (synthetic transport)')
            envelopes.append(json.loads(result.stdout))
            return result.stdout

        monkeypatch.setattr(managed_runtime, 'namespace_probe', isolated_namespace)
        response = product_client.get(f'/stats/view/{service}/{product.server.ip}')
        assert response.status_code == expected
        if code:
            assert response.json == {'status': 'error', 'code': code}
            assert 'private response' not in response.text
        else:
            assert response.json['counters']['requests'] == 20
        assert len(paths) == 1 and paths[0] != '/unexpected-redirect'
        if status != 200:
            assert envelopes == [{'status': status, 'body': ''}]
        assert response.headers['Cache-Control'] == 'no-store'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize('raw', ['not JSON', '{}', '{"status":true,"body":""}',
                                 '{"status":200,"body":"%%%"}', '{"status":403,"body":"eA=="}'])
def test_invalid_container_stats_envelope_is_not_a_valid_snapshot(product_client, product, monkeypatch, raw):
    ServiceSetting.create(server_id=11, service='nginx', setting='dockerized', value='1')
    monkeypatch.setattr(managed_runtime, 'http_stats', lambda *_: raw)
    response = product_client.get(f'/stats/view/nginx/{product.server.ip}')
    assert response.status_code == 502
    assert response.json == {'status': 'error', 'code': 'invalid_response'}
