"""Store the assignment identity separately from profile and row identity."""
from uuid import uuid4

from app.modules.db.db_model import ConnectionProfileUse


def up():
    db = ConnectionProfileUse._meta.database
    with db.atomic():
        if 'assignment_id' not in {c.name for c in db.get_columns('connection_profile_uses')}:
            db.execute_sql('ALTER TABLE connection_profile_uses ADD COLUMN assignment_id VARCHAR(32) NULL')
        uses = ConnectionProfileUse
        rows = list(uses.select(uses.id).where(uses.assignment_id.is_null(True)))
        for row in rows:
            uses.update(assignment_id=uuid4().hex).where((uses.id == row.id) & uses.assignment_id.is_null(True)).execute()


def down():
    raise RuntimeError('Detach connection profiles before downgrade')
