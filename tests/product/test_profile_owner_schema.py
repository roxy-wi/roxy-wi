"""Profile ownership storage must not shift existing server tuple consumers."""
import importlib

import pytest

from app.modules.db import server as servers
from app.modules.db.db_model import Server


@pytest.mark.parametrize('upgraded', [False, True])
def test_server_tuple_contract_with_profile_identity(product, upgraded):
    row = product.server
    if upgraded:
        product.db.execute_sql('ALTER TABLE servers DROP COLUMN profile_identity')
        migration = importlib.import_module('app.modules.db.migrations.20261216010100_profile_owner_identity')
        migration.up()
        assigned = Server.get_by_id(row.server_id).profile_identity
        migration.up()
        assert Server.get_by_id(row.server_id).profile_identity == assigned

    identity = Server.get_by_id(row.server_id).profile_identity
    assert len(identity) == 32
    expected = (row.server_id, row.hostname, row.ip, row.group_id)
    selected = list(servers.select_servers(server=row.ip))[0]
    permitted = list(servers.get_dick_permit(1, disable=0, virt=True, ip=row.ip))[0]
    assert selected[:4] == permitted[:4] == expected
    assert identity not in selected and identity not in permitted
