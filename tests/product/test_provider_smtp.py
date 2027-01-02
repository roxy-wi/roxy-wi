import pytest

from app.modules.common.execution_context import group_settings
from app.modules.tools import alerting
from tests.fixtures.provider_profiles import bind


def test_smtp_tls_before_credentials(product, monkeypatch):
    calls = []

    class Mail:
        def __init__(self, host, port, **kwargs):
            calls.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, context):
            assert context.check_hostname
            calls.append('tls')

        def login(self, username, password):
            calls.append((username, password))

        def send_message(self, message):
            calls.append(message['To'])

    monkeypatch.setattr('smtplib.SMTP', Mail)
    monkeypatch.setattr(alerting.sql, 'get_setting', lambda name: 'from@example.test')
    monkeypatch.setattr(alerting.roxywi_common, 'logging', lambda *a, **k: None)
    disable = bind('smtp', host='mx.example.test', username='sender')
    with group_settings(1):
        alerting.send_email('ops@example.test', 'topic', 'text', True)
    assert calls == [('mx.example.test', 587), 'tls', ('sender', 'synthetic-secret'), 'ops@example.test']
    disable()
    with group_settings(1), pytest.raises(alerting.NotificationDeliveryError):
        alerting.send_email('ops@example.test', 'topic', 'text', True)
    assert len(calls) == 4


def test_unscoped_mail_uses_legacy_settings_without_selecting_profile(product, monkeypatch):
    legacy = dict(mail_smtp_host='legacy.example.test', mail_smtp_port=25,
                  mail_smtp_user='', mail_smtp_password='', mail_ssl=False, mail_from='from@example.test')
    sent = []

    class Mail:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ('legacy.example.test', 25)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send_message(self, message):
            sent.append(message['To'])

    monkeypatch.setattr(alerting.sql, 'get_setting', legacy.__getitem__)
    monkeypatch.setattr(alerting.roxywi_common, 'logging', lambda *args, **kwargs: None)
    monkeypatch.setattr('smtplib.SMTP', Mail)
    bind('smtp', host='mx.example.test', username='sender')
    alerting.send_email('ops@example.test', 'topic', 'text', raise_on_error=True)
    assert sent == ['ops@example.test']


def test_user_invitation_uses_target_group(product_client, monkeypatch):
    from app.modules.common.execution_context import group_id

    recorded = []

    def send(address, subject, _body):
        recorded.append((address, subject, group_id.get()))

    monkeypatch.setattr(alerting, 'send_email', send)
    response = product_client.post('/api/user', json=dict(
        username='invited-test-user', email='new-user@example.test',
        password='InvitationFixturePassword!', group_id=2, role_id=4,
    ))
    assert response.status_code == 201, response.get_json()
    assert recorded == [('new-user@example.test', 'A user has been created for you', 2)]
    assert group_id.get() is None
