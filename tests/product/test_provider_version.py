from unittest.mock import Mock
import pytest
from app.modules.roxywi import roxy
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_version_and_report(product, monkeypatch):
    disable = bind('version', timeout=8)
    get = Mock(return_value=Mock(content=b'11.1', status_code=200))
    monkeypatch.setattr(roxy.requests, 'get', get)
    monkeypatch.setattr(roxy, 'check_ver', lambda: '10')
    assert roxy.check_new_version('roxy-wi') == '11.1'
    assert get.call_count == 2 and get.call_args.kwargs['timeout'] == 8
    assert not get.call_args.kwargs['allow_redirects']
    disable()
    with pytest.raises(RoxywiConflictError):
        roxy.check_new_version('roxy-wi')
