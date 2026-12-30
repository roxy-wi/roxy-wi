import pytest

from app.modules.db.db_model import MM
from app.modules.integrations.providers import mm
from app.modules.tools import alerting
from tests.fixtures.provider_profiles import bind


def test_mm_delivery(product, monkeypatch):
    row = MM.create(group_id=1, chanel_name='ops', token='existing')
    disable = bind('mm', row.id, secret='synthetic-secret', url='https://chat.example.test/hooks/')
    calls = []

    def sent(connection, payload, **kwargs):
        assert connection.credentials['token'] == 'synthetic-secret'
        calls.append((payload, kwargs))
        return b'{"ok":true}'

    monkeypatch.setattr(mm, 'post', sent)
    alerting.mm_send_mess('down', 'critical', channel_id=row.id, expected_group=1)
    payload, args = calls[0]
    assert args['path'] == 'synthetic-secret' and payload['attachments'][0]['text'] == 'down'
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.mm_send_mess('down', 'critical', channel_id=row.id, expected_group=2)
    assert MM.get_by_id(row.id).token == 'existing'
    disable()
    with pytest.raises(alerting.NotificationDeliveryError) as error:
        alerting.mm_send_mess('down', 'critical', channel_id=row.id)
    assert 'synthetic-secret' not in str(error.value)
