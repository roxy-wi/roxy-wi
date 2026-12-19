import pytest

from app.modules.service import managed_runtime as runtime
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_runtime_profile(product, monkeypatch):
    node = product.server
    disable = bind('runtime', node.server_id, host=node.ip, port=1998, timeout=3)
    calls = []
    monkeypatch.setattr(runtime.service_sql, 'select_service_setting', lambda *args: '0')
    monkeypatch.setattr(runtime.haproxy_runtime, 'execute_runtime_command',
                        lambda *args, **kw: calls.append((args, kw)))
    runtime.execute_runtime_command(node.ip, 1999, 'show info')
    assert calls == [((node.ip, 1998, 'show info'), {'timeout': 3})]
    disable()
    with pytest.raises(RoxywiConflictError):
        runtime.execute_runtime_command(node.ip, 1999, 'show info')
