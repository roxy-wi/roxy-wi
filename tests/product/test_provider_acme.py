import pytest
from app.modules.integrations.providers.acme import directory
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_acme_only_production(product):
    assert directory(False) is None
    with pytest.raises(RoxywiValidationError):
        bind('acme', url='https://ca.test/other')
    disable = bind('acme', url='https://ca.test/directory')
    assert directory(False) == 'https://ca.test/directory'
    assert directory(True) is None
    disable()
    with pytest.raises(RoxywiConflictError):
        directory(False)
