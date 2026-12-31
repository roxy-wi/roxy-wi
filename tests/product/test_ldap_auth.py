"""LDAP sign-in and account lookup using the real settings and a local directory stub."""
import json
import sys
from types import ModuleType
from unittest.mock import Mock, call

import pytest

from app.modules.db import sql
from app.modules.db.db_model import User, UserGroups
from app.modules.roxywi import auth, user


pytestmark = pytest.mark.security
LOGIN = 'operator@example.test'
USER_DN = 'uid=operator,dc=example,dc=test'
PASSWORD = ' Synthetic directory password! '
INVALID_INPUTS = [('', PASSWORD), (LOGIN, ''), (LOGIN, None), (LOGIN, 123)]


@pytest.fixture
def directory(product, monkeypatch):
    account = User.create(username=LOGIN, email=LOGIN, password=None, role_id='3',
                          group_id='1', ldap_user=1, enabled=1)
    UserGroups.create(user_id=account.user_id, user_group_id=1, user_role_id=3)
    monkeypatch.setenv('ROXYWI_LDAP_SERVER', 'directory.example.test')
    monkeypatch.setenv('ROXYWI_LDAP_PORT', '1389')
    monkeypatch.setenv('ROXYWI_LDAP_DOMAIN', 'example.test')
    monkeypatch.setenv('ROXYWI_LDAP_USER', 'cn=reader,dc=example,dc=test')
    monkeypatch.setenv('ROXYWI_LDAP_PASSWORD', 'Synthetic reader password!')
    monkeypatch.delenv('ROXYWI_LDAP_TYPE', raising=False)

    ldap = ModuleType('ldap')
    ldap.VERSION3, ldap.OPT_REFERRALS, ldap.SCOPE_SUBTREE = 3, 8, 2
    ldap.LDAPError = type('LDAPError', (Exception,), {})
    ldap.INVALID_CREDENTIALS = type('InvalidCredentials', (ldap.LDAPError,), {})
    ldap.SERVER_DOWN = type('ServerDown', (ldap.LDAPError,), {})
    ldap.filter = Mock()
    ldap.initialize = Mock()
    monkeypatch.setitem(sys.modules, 'ldap', ldap)
    monkeypatch.setitem(sys.modules, 'ldap.filter', ldap.filter)

    def bind(dn, password):
        # A directory may accept an empty password without verifying the user.
        if dn == USER_DN and password and password != PASSWORD:
            raise ldap.INVALID_CREDENTIALS

    connection = ldap.initialize.return_value
    connection.simple_bind_s.side_effect = bind
    connection.search_s.return_value = [(USER_DN, {'mail': [LOGIN.encode()]})]
    return ldap


@pytest.mark.parametrize('credentials', [{}, {'pass': ''}, {'pass': None}, {'pass': ['value']}])
def test_invalid_password_cannot_start_a_session(client, directory, credentials):
    response = client.post('/login', json={'login': LOGIN, **credentials})
    assert response.status_code == 401
    assert client.get_cookie('access_token_cookie') is None
    directory.initialize.assert_not_called()


def test_api_login_rejects_empty_password(client, directory):
    response = client.post('/api/login', json={'login': LOGIN, 'password': ''})
    assert response.status_code == 400
    assert 'access_token' not in response.get_json()
    directory.initialize.assert_not_called()


@pytest.mark.parametrize('login,password', INVALID_INPUTS)
def test_incomplete_credentials_rejected_before_lookup(monkeypatch, login, password):
    monkeypatch.setattr(auth.user_sql, 'get_user_by_username', lambda _: pytest.fail('Unexpected account lookup'))
    with pytest.raises(Exception, match='There is no login or password'):
        auth.check_user_password(login, password)


@pytest.mark.parametrize('login,password', INVALID_INPUTS)
def test_ldap_rejects_incomplete_credentials_independently(directory, login, password):
    assert auth.check_in_ldap(login, password) is False
    directory.initialize.assert_not_called()


def test_incorrect_password_does_not_authenticate_with_the_reader_account(client, directory):
    response = client.post('/login', json={'login': LOGIN, 'pass': 'Incorrect!'})
    assert response.status_code == 401
    assert client.get_cookie('access_token_cookie') is None
    directory.initialize.return_value.simple_bind_s.assert_called_with(USER_DN, 'Incorrect!')
    directory.initialize.return_value.unbind.assert_called_once_with()


@pytest.mark.parametrize('results', [[], [(None, ['referral'])], [('', {})]])
def test_sign_in_requires_a_user_dn(directory, results):
    connection = directory.initialize.return_value
    connection.search_s.return_value = results
    assert auth.check_in_ldap(LOGIN, PASSWORD) is False
    assert connection.simple_bind_s.call_count == 1


def test_sign_in_preserves_password_whitespace(client, directory):
    response = client.post('/login', json={'login': LOGIN, 'pass': PASSWORD})
    assert response.status_code == 200
    assert client.get_cookie('access_token_cookie') is not None
    directory.initialize.return_value.simple_bind_s.assert_called_with(USER_DN, PASSWORD)


@pytest.mark.parametrize('setting,scheme', [('0', 'ldap'), ('1', 'ldaps')])
def test_sign_in_and_lookup_use_configured_transport(directory, setting, scheme):
    sql.update_setting('ldap_type', setting, 1)
    assert auth.check_in_ldap(LOGIN, PASSWORD)
    assert json.loads(user.get_ldap_email(LOGIN)) == [LOGIN, 'example.test']
    assert directory.initialize.call_args_list == [call(f'{scheme}://directory.example.test:1389/')] * 2
    assert directory.initialize.return_value.unbind.call_count == 2


def test_ldaps_failure_does_not_retry_over_plain_ldap(client, directory, monkeypatch):
    monkeypatch.setenv('ROXYWI_LDAP_TYPE', '1')
    directory.initialize.return_value.simple_bind_s.side_effect = directory.SERVER_DOWN
    response = client.post('/login', json={'login': LOGIN, 'pass': PASSWORD})
    assert response.status_code == 401
    assert client.get_cookie('access_token_cookie') is None
    directory.initialize.assert_called_once_with('ldaps://directory.example.test:1389/')
    directory.initialize.return_value.unbind.assert_called_once_with()
