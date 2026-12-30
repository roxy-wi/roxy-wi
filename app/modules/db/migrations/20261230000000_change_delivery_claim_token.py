"""Assign a unique identity to each acquired Change Center delivery."""
from peewee import CharField, SqliteDatabase
from playhouse.migrate import MySQLMigrator, SqliteMigrator, migrate

from app.modules.db.db_model import ConfigChangeDelivery


def up():
    """Existing in-flight rows get a token only when reclaimed."""
    database = ConfigChangeDelivery._meta.database
    table = ConfigChangeDelivery._meta.table_name
    if 'claim_token' not in {column.name for column in database.get_columns(table)}:
        migrator = SqliteMigrator(database) if isinstance(database, SqliteDatabase) else MySQLMigrator(database)
        migrate(migrator.add_column(table, 'claim_token', CharField(max_length=32, null=True)))


def down():
    """Retain acquisition identities for any currently claimed deliveries."""
    raise RuntimeError('Delivery claim identities must be retained')
