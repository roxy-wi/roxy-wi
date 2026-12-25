import pytest

from app.modules.service import managed_runtime as runtime
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_nginx_statistics_profile(product, monkeypatch):
    node = product.server
    disable = bind('nginx', node.server_id, host=node.ip, port=8086, username='observer')
    calls = []
    monkeypatch.setattr(runtime.service_sql, 'select_service_setting', lambda *args: '1')
    monkeypatch.setattr(runtime, 'http_stats', lambda *args: calls.append(args) or 'ready')
    runtime.statistics_response(node.ip, 'nginx', 8080, 'status', 'local', 'local')
    assert calls[0][1:] == ('nginx', 8086, 'status', 'observer', 'synthetic-secret')
    disable()
    with pytest.raises(RoxywiConflictError):
        runtime.statistics_response(node.ip, 'nginx', 8080, 'status', 'local', 'local')
