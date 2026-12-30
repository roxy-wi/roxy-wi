import pytest

from app.modules.db.db_model import Telegram
from app.modules.integrations.providers import telegram
from app.modules.tools import alerting
from tests.fixtures.provider_profiles import bind


def test_telegram_delivery(product, monkeypatch):
    row = Telegram.create(group_id=1, chanel_name='ops', token='existing')
    disable = bind('telegram', row.id, secret='12345:synthetic-secret', url='https://api.telegram.org/')
    calls = []

    def sent(connection, payload, **kwargs):
        assert connection.credentials['token'] == '12345:synthetic-secret'
        calls.append((payload, kwargs))
        return b'{"ok":true}'

    monkeypatch.setattr(telegram, 'post', sent)
    alerting.telegram_send_mess('down', 'critical', channel_id=row.id, expected_group=1)
    payload, args = calls[0]
    assert args['path'] == 'bot12345:synthetic-secret/sendMessage' and payload['chat_id'] == 'ops'
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.telegram_send_mess('down', 'critical', channel_id=row.id, expected_group=2)
    assert Telegram.get_by_id(row.id).token == 'existing'
    monkeypatch.setattr(telegram, 'post', lambda *a, **k: b'{"ok":false}')
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.telegram_send_mess('down', 'critical', channel_id=row.id)
    disable()
    with pytest.raises(alerting.NotificationDeliveryError) as error:
        alerting.telegram_send_mess('down', 'critical', channel_id=row.id)
    assert 'synthetic-secret' not in str(error.value)
