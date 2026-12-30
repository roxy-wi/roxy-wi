import pytest

from app.modules.service.le import le_profiles
from app.modules.service.le.le_certbot import dns_command
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_route53_profile_and_certbot_credentials(product, tmp_path):
    item = le_profiles.save(dict(name='Zone', provider='route53', api_token='old-secret',
                                 api_key='old-key', propagation_seconds=45), 1)
    disable = bind('route53', item['id'], username='profile-key')
    data = dict(type='route53', dns_profile_id=item['id'], domains=['www.example.test'])
    config = le_profiles.resolve(data, 1)
    assert config['profile_revision'] == item['revision'] + 1
    assert config['api_token'] == 'synthetic-secret'
    assert config['propagation_seconds'] == 45
    dns_command(config, tmp_path, 42, test=True)
    file = tmp_path / 'credentials.ini'
    assert file.stat().st_mode & 0o077 == 0
    assert 'synthetic-secret' in file.read_text() and 'old-secret' not in file.read_text()
    assert 'profile-key' in file.read_text()
    assert 'synthetic-secret' not in str(le_profiles.public(le_profiles.get(item['id'], 1)))
    disable()
    with pytest.raises(RoxywiConflictError):
        le_profiles.resolve(data, 1)
    le_profiles.delete(item['id'], 1)
