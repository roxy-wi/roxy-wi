from unittest.mock import Mock
import pytest

from app.modules.integrations.providers.ldap import connect
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_ldap_directory_identity(product):
    ldap = Mock()
    disable = bind('ldap', host='directory.example.test', username='cn=reader,dc=example')
    client, user, password = connect(ldap, 'ldap://old', 'old', 'old')
    ldap.initialize.assert_called_once_with('ldaps://directory.example.test:636/')
    client.set_option.assert_any_call(ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_DEMAND)
    assert (user, password) == ('cn=reader,dc=example', 'synthetic-secret')
    disable()
    with pytest.raises(RoxywiConflictError):
        connect(ldap, 'ldap://old', 'old', 'old')
