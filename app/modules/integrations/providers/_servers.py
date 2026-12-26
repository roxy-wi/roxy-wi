"""Server ownership is independent of which transport adapters are installed."""
from app.modules.db import profile_owners
from app.modules.db.connection_profiles import binding
from app.modules.integrations.provider_profiles import Owner, active, registry, release


def owners(group):
    return {str(row.server_id): Owner(row.hostname, host=row.ip, identity=row.profile_identity) for row in profile_owners.servers(group)}


def _server_providers():
    return (key for key, spec in registry().items() if spec.owns_server)


def has_profiles(row, *, lock=False):
    return any(binding(int(row.group_id), 'native_' + name, row.server_id, lock=lock)
               for name in _server_providers())


def release_profiles(row):
    for name in _server_providers():
        release(name, int(row.group_id), row.server_id)


def statistics(server, service, port, user, password):
    spec = registry().get(service)
    if spec and spec.http_stats:
        selected = active(service, server.group_id, server.server_id, expected=Owner('', host=server.ip))
        if selected:
            return selected.settings['port'], selected.settings['username'], selected.credentials['password']
    return port, user, password
