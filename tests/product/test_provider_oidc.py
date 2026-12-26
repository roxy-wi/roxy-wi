import pytest
from app.modules.db.db_model import OidcProvider
from app.modules.integrations.provider_profiles import catalog
from app.modules.integrations.providers.oidc import exchange
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_oidc_discovery_cannot_retarget_secret(product):
    endpoint = 'https://identity.example.test/token'
    owner = OidcProvider.create(slug='company', label='Identity', client_id='roxy', token_endpoint=endpoint)
    selected = next(item for item in catalog(1, 1)['bindings']
                    if item['provider'] == 'oidc' and item['owner'] == str(owner.id))
    assert selected['owner_identity'] == owner.profile_identity
    disable = bind('oidc', owner.id, url=endpoint, username='roxy')
    assert exchange(owner, endpoint).credentials['password'] == 'synthetic-secret'
    with pytest.raises(RoxywiValidationError):
        exchange(owner, endpoint + '/elsewhere')
    disable()
    with pytest.raises(RoxywiConflictError):
        exchange(owner, endpoint)
