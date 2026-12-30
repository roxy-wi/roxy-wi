"""Non-recycled identities for rows that own assigned outbound credentials."""
from uuid import uuid4

from app.modules.db.db_model import (
    Backup, GitSetting, LetsEncryptDnsProfile, MM, OidcProvider, PD, S3Backup, Server, Slack, Telegram,
)


def up():
    for model in (Backup, GitSetting, LetsEncryptDnsProfile, MM, OidcProvider, PD, S3Backup, Server, Slack, Telegram):
        database = model._meta.database
        table = model._meta.table_name
        pk = model._meta.primary_key
        with database.atomic():
            if 'profile_identity' not in {c.name for c in database.get_columns(table)}:
                database.execute_sql(f'ALTER TABLE {table} ADD COLUMN profile_identity VARCHAR(32) NULL')
            condition = model.profile_identity.is_null(True)
            for row in list(model.select(pk).where(condition)):
                model.update(profile_identity=uuid4().hex).where((pk == row.get_id()) & condition).execute()


def down():
    raise RuntimeError('Detach provider profiles before downgrade')
