"""Retire the Roxy-WI setting for the removed Runtime API state-file writer."""

from app.modules.db.db_model import Groups, Setting


def up():
    Setting.delete().where(Setting.section == 'haproxy', Setting.param == 'server_state_file').execute()


def down():
    """Recreate the former default path for each group on downgrade."""
    with Setting._meta.database.atomic():
        for group in Groups.select(Groups.group_id):
            Setting.insert(
                param='server_state_file', section='haproxy', group_id=group.group_id,
                value='/etc/haproxy/haproxy.state', desc='Path to the HAProxy state file',
            ).on_conflict_ignore().execute()
