from datetime import datetime
import pytest

from app.modules.db.db_model import Server, Backup, BackupSchedule
from app.modules.integrations.provider_profiles import catalog
from app.modules.integrations.providers.sftp import settings
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_sftp_endpoint(product):
    server = Server.create(hostname='sftp-test', ip='192.0.2.178', group_id='1')
    row = Backup.create(server_id=str(server.server_id), time='daily', description='test',
                        rserver='files.test', rpath='/backups', cred_id=1, type='backup')
    BackupSchedule.create(kind='fs', backup_id=row.id, timezone='UTC', next_run_at=datetime.now())
    assert settings(row, server) is None
    selected = next(item for item in catalog(1, 1)['bindings']
                    if item['provider'] == 'sftp' and item['owner'] == str(row.id))
    assert selected['owner_identity'] == row.profile_identity
    disable = bind('sftp', row.id, username='backup', host='files.test', port=2222)
    result = settings(row, server)
    assert (result['port'], result['user'], result['password']) == (2222, 'backup', 'synthetic-secret')
    row.rserver = 'unexpected.test'
    with pytest.raises(RoxywiValidationError):
        settings(row, server)
    disable()
    with pytest.raises(RoxywiConflictError):
        settings(row, server)
