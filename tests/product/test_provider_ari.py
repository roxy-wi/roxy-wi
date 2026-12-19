import pytest
from app.modules.integrations.providers.ari import options, validate
from tests.fixtures.provider_profiles import bind


def test_ari_directory_policy(product):
    assert options()['timeout'] == (5, 15)
    disable = bind('ari', timeout=6)
    assert options() == dict(timeout=6, allow_redirects=False)
    validate('https://acme-v02.api.letsencrypt.org/acme/renewal-info', options())
    with pytest.raises(ValueError):
        validate('https://different.test/', options())
    disable()
    with pytest.raises(ValueError):
        options()
