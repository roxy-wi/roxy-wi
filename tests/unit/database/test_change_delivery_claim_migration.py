import importlib

from peewee import SqliteDatabase

from app.modules.db.db_model import ConfigChangeDelivery


def test_claim_identity_migration_preserves_existing_rows_and_is_repeatable(tmp_path):
    migration = importlib.import_module(
        'app.modules.db.migrations.20261230000000_change_delivery_claim_token'
    )
    database = SqliteDatabase(tmp_path / 'migration.db')
    database.connect()
    try:
        database.execute_sql('CREATE TABLE config_change_deliveries ('
                             'id INTEGER PRIMARY KEY, status TEXT, attempts INTEGER)')
        database.execute_sql("INSERT INTO config_change_deliveries VALUES (7, 'delivering', 2)")
        with database.bind_ctx([ConfigChangeDelivery], bind_refs=False, bind_backrefs=False):
            migration.up()
            migration.up()
            assert database.execute_sql('SELECT id, status, attempts, claim_token '
                                        'FROM config_change_deliveries').fetchall() == [(7, 'delivering', 2, None)]
    finally:
        database.close()
