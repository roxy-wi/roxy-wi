"""Existing webhooks continue to use local settings."""
from app.modules.db.db_model import ConfigChangeWebhook


def up():
    database = ConfigChangeWebhook._meta.database
    table = ConfigChangeWebhook._meta.table_name
    if 'profile_binding' not in {column.name for column in database.get_columns(table)}:
        database.execute_sql('ALTER TABLE config_change_webhooks ADD COLUMN profile_binding TEXT NULL')


def down():
    raise RuntimeError('Detach profile-backed webhooks and drain queued deliveries before rollback')
