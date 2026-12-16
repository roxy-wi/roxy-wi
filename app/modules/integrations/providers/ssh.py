from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Owner, Provider, active
from app.modules.roxywi.exception import RoxywiValidationError


def owners(group):
    return {str(row.server_id): Owner(row.hostname, host=row.ip, port=row.port,
                                      identity=row.profile_identity)
            for row in profile_owners.servers(group) if row.ssh_host_key}


SPEC = Provider('SSH', 'tcp', 'password', owners, port=22, username=True, owns_server=True)


def settings(server):
    connection = active('ssh', server.group_id, server.server_id,
                        expected=Owner('', host=server.ip, port=int(server.port)))
    if not connection:
        return None
    if not server.ssh_host_key:
        raise RoxywiValidationError('Confirm the SSH host key before using a profile')
    return dict(enabled=0, user=connection.settings['username'], port=connection.settings['port'],
                password=connection.credentials['password'], key=None, passphrase=None,
                host_key=dict(host=server.ip, port=server.port, key=server.ssh_host_key))
