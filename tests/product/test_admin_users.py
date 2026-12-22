"""Account creation through the administration form and the public API."""
import pytest

from app.modules.db.db_model import User


@pytest.mark.parametrize('path,credentials', [
    ('/user', {}),
    ('/user', {'password': 'too-short'}),
    ('/user', {'password': 'SyntheticPassword123!', 'ldap_login': 'operator'}),
    ('/api/user', {'ldap_login': 'operator'}),
])
def test_account_requires_one_supported_authentication_method(product_client, monkeypatch, path, credentials):
    monkeypatch.setenv('ROXYWI_LDAP_ENABLE', '1')
    monkeypatch.setattr('app.modules.roxywi.user.get_ldap_email', lambda _: pytest.fail('Unexpected lookup'))
    response = product_client.post(path, json={
        'username': 'operator@example.test', 'email': 'operator@example.test', **credentials,
    })
    assert response.status_code in (400, 422)
    assert not User.select().where(User.username == 'operator@example.test').exists()


@pytest.mark.parametrize('enabled,lookup', [
    ('0', None),
    ('1', '["other@example.test", "example.test"]'),
    ('1', '["operator@example.test", "other.test"]'),
])
def test_ldap_create_rechecks_directory_identity(product_client, monkeypatch, enabled, lookup):
    def directory(login):
        assert login == 'operator'
        if lookup is None:
            pytest.fail('The directory is disabled')
        return lookup

    monkeypatch.setenv('ROXYWI_LDAP_ENABLE', enabled)
    monkeypatch.setattr('app.modules.roxywi.user.get_ldap_email', directory)
    response = product_client.post('/user', json={
        'username': 'operator@example.test', 'email': 'operator@example.test', 'ldap_login': 'operator',
    })
    assert response.status_code == (403 if enabled == '0' else 400)
    assert response.json['status'] == 'failed'
    assert not User.select().where(User.username == 'operator@example.test').exists()


def test_failed_initial_role_rolls_back_user_creation(product_client, monkeypatch):
    def fail_membership(*_):
        raise RuntimeError('Test membership failure')

    monkeypatch.setattr('app.modules.db.user.update_user_role', fail_membership)
    monkeypatch.setattr('app.modules.roxywi.user.alerting.send_email', lambda *_: pytest.fail('Unexpected email'))
    response = product_client.post('/user', json={
        'username': 'operator', 'email': 'operator@example.test', 'password': 'SyntheticPassword123!',
    })
    assert response.status_code == 500
    assert response.json['status'] == 'failed'
    assert not User.select().where(User.username == 'operator').exists()
