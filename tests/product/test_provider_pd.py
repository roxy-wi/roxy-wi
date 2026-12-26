import pytest

from app.modules.db.db_model import PD
from app.modules.integrations.providers import pd
from app.modules.tools import alerting
from tests.fixtures.provider_profiles import bind


def test_pd_delivery(product, monkeypatch):
    row = PD.create(group_id=1, chanel_name='ops', token='existing')
    disable = bind('pd', row.id, secret='synthetic-secret', url='https://events.pagerduty.com/v2/enqueue')
    calls = []

    def sent(connection, payload, **kwargs):
        assert connection.credentials['token'] == 'synthetic-secret'
        calls.append((payload, kwargs))
        return b'{"ok":true}'

    monkeypatch.setattr(pd, 'post', sent)
    alerting.pd_send_mess('down', 'critical', channel_id=row.id, expected_group=1)
    payload, args = calls[0]
    assert payload['routing_key'] == 'synthetic-secret' and payload['event_action'] == 'trigger'
    alerting.pd_send_mess('up', 'info', channel_id=row.id)
    assert calls[-1][0]['event_action'] == 'resolve'
    with pytest.raises(alerting.NotificationDeliveryError):
        alerting.pd_send_mess('down', 'critical', channel_id=row.id, expected_group=2)
    assert PD.get_by_id(row.id).token == 'existing'
    disable()
    with pytest.raises(alerting.NotificationDeliveryError) as error:
        alerting.pd_send_mess('down', 'critical', channel_id=row.id)
    assert 'synthetic-secret' not in str(error.value)
