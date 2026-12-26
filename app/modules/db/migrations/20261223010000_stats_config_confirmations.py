"""Single-use HAProxy Stats configuration confirmations."""
from app.modules.db.db_model import StatsConfigConfirmation


def up():
    StatsConfigConfirmation._meta.database.create_tables([StatsConfigConfirmation], safe=True)


def down():
    StatsConfigConfirmation._meta.database.drop_tables([StatsConfigConfirmation], safe=True)
