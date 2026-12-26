"""Coordinate profile references with their owners' changes."""
from contextlib import ExitStack, contextmanager

from app.modules.db import backup, channel, profile_owners, server
from app.modules.db.connection_profiles import binding
from app.modules.integrations import connection_profiles, provider_profiles
from app.modules.integrations.providers import _servers
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiResourceNotFound
from app.modules.service.ha_mutation import mutation


@contextmanager
def _groups(*groups):
    # Assignment takes the same consuming-group lock before locking any owner
    # or reference. Moves always take source and target in ascending order.
    # This serializes decisions even when the relevant binding does not exist.
    with ExitStack() as stack:
        for group in sorted({int(group) for group in groups}):
            stack.enter_context(connection_profiles.write_transaction(group_id=group))
        yield


def _unchanged_owner(row, expected):
    if (row is None or int(row.group_id) != int(expected.group_id)
            or row.profile_identity != expected.profile_identity):
        raise RoxywiConflictError('Integration ownership changed; reload and retry')


@contextmanager
def locked_server(row, *target_groups):
    with _groups(row.group_id, *target_groups):
        current = profile_owners.server(row.server_id)
        _unchanged_owner(current, row)
        yield current


def _server_has_profiles(row):
    group = int(row.group_id)
    return _servers.has_profiles(row, lock=True) or any(
        binding(group, 'native_' + kind, ident, lock=True)
        for kind, ident in profile_owners.server_backup_ids(row.server_id)
    )


def update_server(current, group, **values):
    with mutation(server_ids=[current.server_id]), locked_server(current, group) as row:
        if int(group) != int(row.group_id) and _server_has_profiles(row):
            raise RoxywiConflictError('Detach server and backup connection profiles before moving a server')
        server.update_server(group=group, server_id=row.server_id, **values)


def delete_server(row):
    """Call only under locked_server, after checking server dependencies."""
    _servers.release_profiles(row)
    return server.delete_server(row.server_id)


@contextmanager
def locked_backup(kind, ident, target_server_id=None):
    """Hold owning group and backup rows through a service mutation."""
    original = backup.get_backup(ident, kind)
    source_id = profile_owners.backup_server_id(kind, original)
    src = server.get_server(source_id)
    dest = server.get_server(target_server_id) if target_server_id is not None else src
    with _groups(src.group_id, dest.group_id):
        # Lock parent servers before the backup, in deterministic order.
        for node in sorted({row.server_id: row for row in (src, dest)}.values(),
                           key=lambda row: row.server_id):
            _unchanged_owner(profile_owners.server(node.server_id), node)
        row = profile_owners.backup(kind, ident)
        if row is None:
            raise RoxywiResourceNotFound()
        if (row.profile_identity != original.profile_identity
                or int(profile_owners.backup_server_id(kind, row)) != int(source_id)):
            raise RoxywiConflictError('Backup ownership changed; reload and retry')
        yield int(src.group_id), int(source_id)


def update_backup(kind, ident, **values):
    proposed = values.get('server_id')
    with locked_backup(kind, ident, proposed) as (group, source):
        if proposed is not None and int(proposed) != source and binding(
                group, 'native_' + profile_owners.backup_provider(kind), ident, lock=True):
            raise RoxywiConflictError('Detach the connection profile before moving a backup')
        backup.update_backup_job(ident, kind, **values)


def delete_backup(kind, ident):
    with locked_backup(kind, ident) as (group, _source):
        provider_profiles.release(profile_owners.backup_provider(kind), group, ident)
        backup.delete_backup(ident, kind)


def delete_channel(kind, ident):
    try:
        row = channel.select_receiver(kind, ident)
    except RoxywiResourceNotFound:
        return
    with _groups(row.group_id):
        _unchanged_owner(profile_owners.channel(kind, ident), row)
        provider_profiles.release(kind, int(row.group_id), ident)
        channel.delete_receiver(kind, ident)
