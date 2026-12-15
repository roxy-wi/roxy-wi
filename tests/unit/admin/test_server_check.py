from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.routes.server import routes


@pytest.mark.parametrize('description, expected', [
    (None, ''),
    ('', ''),
    ("Team's proxy", 'Teams proxy'),
])
def test_check_server_serializes_optional_description(app, monkeypatch, description, expected):
    server = SimpleNamespace(
        hostname='proxy', ip='192.0.2.10', port=22, enabled=True, cred_id=1,
        group_id=1, firewall_enable=False, master=0, type_ip=0,
        description=description, protected=False,
    )
    monkeypatch.setattr(routes.server_sql, 'get_server', lambda server_id: server)
    monkeypatch.setattr(routes.server_mod, 'server_is_up', Mock(return_value='up'))

    with app.test_request_context('/server/check/server/1'):
        response = routes.check_server(1)

    assert response.status_code == 200
    data = response.get_json()
    assert data['description'] == expected
    assert data['status'] == 'up'
