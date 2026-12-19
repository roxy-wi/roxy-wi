from app.modules.db.db_model import ConnectionProfileUse


def up():
    db = ConnectionProfileUse._meta.database
    if 'pinned_revision' not in {c.name for c in db.get_columns('connection_profile_uses')}:
        db.execute_sql('ALTER TABLE connection_profile_uses ADD COLUMN pinned_revision INTEGER NULL')


def down():
    raise RuntimeError('Detach provider profiles before downgrade')
