import pytest

from app.modules.service import managed_runtime as runtime
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


@pytest.mark.parametrize('dockerized', ['0', '1'])
def test_apache_statistics_profile(product, monkeypatch, dockerized):
    node = product.server
    disable = bind('apache', node.server_id, host=node.ip, port=8086, username='observer')
    calls = []
    monkeypatch.setattr(runtime.service_sql, 'select_service_setting', lambda *args: dockerized)

    def http_get(url, **options):
        calls.append(('http', url, options))
        response = runtime.requests.Response()
        response.status_code, response.encoding = 200, 'utf-8'
        response._content = b'ready'
        return response

    def container_probe(server, service, port, path, user, password):
        calls.append(('container', server.server_id, service, port, path, user, password))
        return 'ready'

    monkeypatch.setattr(runtime.requests, 'get', http_get)
    monkeypatch.setattr(runtime, 'http_stats', container_probe)
    result = runtime.statistics_response(node.ip, 'apache', 8080, 'status', 'local', 'local')
    assert result.status_code == 200 and result.text == 'ready'
    expected = (
        ('container', node.server_id, 'apache', 8086, 'status', 'observer', 'synthetic-secret')
        if dockerized == '1' else
        ('http', f'http://{node.ip}:8086/status', dict(
            auth=('observer', 'synthetic-secret'), timeout=5, allow_redirects=False))
    )
    assert calls == [expected]
    disable()
    with pytest.raises(RoxywiConflictError):
        runtime.statistics_response(node.ip, 'apache', 8080, 'status', 'local', 'local')
    assert calls == [expected], 'A disabled profile must not retry using local settings'
