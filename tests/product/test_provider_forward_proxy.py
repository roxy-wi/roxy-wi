import pytest

from app.modules.common.common import return_proxy_dict
from app.modules.integrations.providers.forward_proxy import url
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_forward_proxy_selection(product):
    assert url('local') == 'local'
    with pytest.raises(RoxywiValidationError):
        bind('forward_proxy', url='https://proxy.test/secret')
    disable = bind('forward_proxy', url='https://proxy.test:8443/')
    assert return_proxy_dict() == {'http': 'https://proxy.test:8443', 'https': 'https://proxy.test:8443'}
    disable()
    with pytest.raises(RoxywiConflictError):
        return_proxy_dict()
