from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Owner, Provider, active
from app.modules.service.backup_scheduler import ensure_editable


def owners(group):
    return {str(row.id): Owner(f'{row.rserver} · #{row.id}', host=row.rserver, identity=row.profile_identity)
            for row in profile_owners.backup_rows('sftp', group)}


SPEC = Provider('SFTP', 'tcp', 'password', owners, username=True, port=22,
                changed=lambda _group, owner: ensure_editable('fs', int(owner)))


def settings(config, server):
    if getattr(config, 'id', None):
        connection = active('sftp', server.group_id, config.id, expected=Owner('', host=config.rserver))
        if connection:
            return dict(enabled=0, user=connection.settings['username'], port=connection.settings['port'],
                        password=connection.credentials['password'], key=None, passphrase=None)
    return None
