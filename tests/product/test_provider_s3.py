from datetime import datetime
import pytest

from app.modules.db.db_model import Server, S3Backup, BackupSchedule
from app.modules.integrations.provider_profiles import catalog
from app.modules.service import backup_transfer
from app.modules.roxywi.exception import RoxywiValidationError, RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_s3_signed_client(product, monkeypatch):
    server = Server.create(hostname='s3-test', ip='192.0.2.177', group_id='1')
    row = S3Backup.create(server_id=str(server.server_id), time='daily', description='test',
                          bucket='test', s3_server='store.test', access_key='old', secret_key='local')
    BackupSchedule.create(kind='s3', backup_id=row.id, timezone='UTC', next_run_at=datetime.now())
    monkeypatch.setattr(backup_transfer.boto3, 'client', lambda name, **options: options)
    assert backup_transfer.s3_client(row)['aws_secret_access_key'] == 'local'
    selected = next(item for item in catalog(1, 1)['bindings']
                    if item['provider'] == 's3' and item['owner'] == str(row.id))
    assert selected['owner_identity'] == row.profile_identity
    disable = bind('s3', row.id, username='access', url='https://store.test')
    settings = backup_transfer.s3_client(row)
    assert settings['aws_secret_access_key'] == 'synthetic-secret'
    assert settings['aws_access_key_id'] == 'access'
    row.s3_server = 'unexpected.test'
    with pytest.raises(RoxywiValidationError):
        backup_transfer.s3_client(row)
    disable()
    with pytest.raises(RoxywiConflictError):
        backup_transfer.s3_client(row)
