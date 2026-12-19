import pytest

from app.modules.db.db_model import Slack
from app.modules.integrations.providers import slack
from app.modules.tools import alerting
from tests.fixtures.provider_profiles import bind


def test_slack_delivery(product, monkeypatch):
    row = Slack.create(group_id=1, chanel_name='ops', token='existing')
    disable = bind('slack', row.id, secret='synthetic-secret', url='https://slack.com/api/chat.postMessage')
    calls = []

    def sent(connection, payload, **kwargs):
        assert connection.credentials['token'] == 'synthetic-secret'
        calls.append((payload, kwargs))
        return b'{"ok":true}'

    monkeypatch.setattr(slack, 'post', sent)
    alerting.slack_send_mess('down', 'critical', channel_id=row.id, expected_group=1)
    payload, args = calls[0]
    assert args['bearer'] and payload['channel'] == '#ops'
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.slack_send_mess('down', 'critical', channel_id=row.id, expected_group=2)
    assert Slack.get_by_id(row.id).token == 'existing'
    monkeypatch.setattr(slack, 'post', lambda *a, **k: b'{"ok":false}')
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.slack_send_mess('down', 'critical', channel_id=row.id)
    disable()
    with pytest.raises(alerting.NotificationDeliveryError) as error:
        alerting.slack_send_mess('down', 'critical', channel_id=row.id)
    assert 'synthetic-secret' not in str(error.value)
