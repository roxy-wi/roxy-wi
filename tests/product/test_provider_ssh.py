import pytest

from app.modules.db.db_model import Server
from app.modules.integrations.provider_profiles import catalog
from app.modules.integrations.providers.ssh import settings
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from app.modules.server.ssh import return_ssh_keys_path
from tests.fixtures.provider_profiles import bind


def test_ssh_preserves_host_key(product):
    server = Server.create(hostname='ssh-test', ip='192.0.2.179', group_id='1', port=2202, ssh_host_key='confirmed')
    selected = next(item for item in catalog(1, 1)['bindings']
                    if item['provider'] == 'ssh' and item['owner'] == str(server.server_id))
    assert selected['owner_identity'] == server.profile_identity
    disable = bind('ssh', server.server_id, username='ops', host=server.ip, port=2202)
    params = return_ssh_keys_path(server.ip)
    assert params['host_key'] == dict(host=server.ip, port=2202, key='confirmed')
    assert params['user'] == 'ops' and params['password'] == 'synthetic-secret'
    server.ssh_host_key = None
    with pytest.raises(RoxywiValidationError):
        settings(server)
    disable()
    with pytest.raises(RoxywiConflictError):
        settings(server)
