"""Portable metric history queries on the configured SQLite or MySQL/MariaDB DB."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from app.modules.db import metric
from app.modules.db.db_model import (
    ApacheMetrics,
    Metrics,
    MetricsHttpStatus,
    NginxMetrics,
    WafMetrics,
)


@pytest.mark.parametrize('service,model,values', [
    ('haproxy', Metrics, {'curr_con': 10, 'cur_ssl_con': 0, 'sess_rate': 2, 'max_sess_rate': 4}),
    ('http_metrics', MetricsHttpStatus, {'ok_ans': 1, 'redir_ans': 2, 'not_found_ans': 3, 'err_ans': 4}),
    ('nginx', NginxMetrics, {'conn': 10}),
    ('apache', ApacheMetrics, {'conn': 10}),
    ('waf', WafMetrics, {'conn': 10}),
])
def test_history_sampling_preserves_order_and_window(service, model, values, monkeypatch):
    now = datetime(2026, 12, 24, 12)
    monkeypatch.setattr(metric, 'utc_now', lambda: now)
    address = f'{uuid4().hex}.example.test'
    database = model._meta.database
    with database.atomic() as transaction:
        # Distinct dates exercise both window boundaries and the sampling order.
        dates = [now - timedelta(minutes=minute) for minute in range(721, -1, -1)]
        rows = [dict(serv=address, date=date, **values) for date in dates]
        model.insert_many(rows).execute()
        model.create(serv='other-' + address, date=now, **values)
        model.create(serv=address, date=now + timedelta(minutes=1), **values)
        for minutes, step in ((1, 1), (30, 1), (60, 2), (180, 5), (360, 7), (720, 9)):
            expected = [date for date in dates if date >= now - timedelta(minutes=minutes)][::step]
            result = metric.select_metrics(address, service, time_range=minutes)
            assert [row['date'] for row in result] == expected
            assert all(row['serv'] == address and all(row[name] == value for name, value in values.items())
                       for row in result)
            assert all('event_id' not in row and 'event_key' not in row for row in result)
        transaction.rollback()
