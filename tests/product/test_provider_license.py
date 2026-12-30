from unittest.mock import Mock
import pytest
from app.modules.roxywi import roxy
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_license_uses_only_official_endpoint(product, monkeypatch):
    disable = bind('license')
    post = Mock(return_value=Mock(status_code=200, json=lambda: dict(status=1, plan='test', method='test')))
    monkeypatch.setattr(roxy.requests, 'post', post)
    monkeypatch.setattr(roxy.roxy_sql, 'update_user_status', Mock())
    monkeypatch.setattr(roxy.roxywi_common, 'logging', Mock())
    roxy.update_user_status()
    assert post.call_args.args[0] == 'https://roxy-wi.org/user/license'
    assert post.call_args.kwargs['json']['license'] == 'synthetic-secret'
    assert not post.call_args.kwargs['allow_redirects']
    disable()
    with pytest.raises(RoxywiConflictError):
        roxy.update_user_status()
    assert post.call_count == 1
