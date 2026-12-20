"""Keep explicit SSH Stats and container mode mutually exclusive across writers."""
from contextlib import contextmanager, ExitStack, nullcontext
from contextvars import ContextVar
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
import os

from app.modules.common.file_lock import file_lock
from app.modules.connectors import containers
from app.modules.db import service as service_sql, sql
from app.modules.db.db_model import Server
from app.modules.roxy_wi_tools import GetConfigVar
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiPermissionError, RoxywiValidationError
from app.modules.service import container_settings
from app.modules.service.ha_topology import owned
from app.modules.service.stats import haproxy_stats

_held = ContextVar('haproxy_install_mode', default=None)


class HaproxyStatsModeError(RoxywiValidationError):
    def __init__(self):
        super().__init__('Select TCP for HAProxy Stats before switching to Docker or Podman.')


def guard(service, server_ids, *, blocking=False):
    return _guard(server_ids, blocking=blocking) if service == 'haproxy' else nullcontext()


@contextmanager
def _guard(server_ids, *, blocking):
    ids = {int(server_id) for server_id in server_ids}
    if not ids:
        yield
        return
    prior = _held.get()
    held = prior.ids if owned(prior) else set()
    new = ids - held
    if held and new and min(new) < max(held):
        raise RoxywiConflictError('HAProxy settings or installation changed; retry the request')
    directory = Path(GetConfigVar().get_config_var('main', 'lib_path')) / 'haproxy-install-mode-locks'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        try:
            for server_id in sorted(new):
                stack.enter_context(file_lock(directory / f'{server_id}.lock', blocking=blocking))
        except BlockingIOError:
            raise RoxywiConflictError('HAProxy settings or installation are being changed; retry the request') from None
        lease = SimpleNamespace(owner=(os.getpid(), get_ident()), active=True, ids=held | ids)
        token = _held.set(lease)
        try:
            yield
        finally:
            lease.active = False
            _held.reset(token)


def validate_switch(service, server_ids, engine):
    if service != 'haproxy' or engine == 'native':
        return
    for server_id in sorted(set(server_ids)):
        method = service_sql.select_service_setting(server_id, 'haproxy', 'stats_transport')
        try:
            haproxy_stats.validate_transport(method if method != '0' else 'tcp', '1')
        except haproxy_stats.StatsError:
            raise HaproxyStatsModeError() from None


def binding_settings(server_id, engine, *, can_change_identity):
    """Build the whole binding before persisting a Tools API mode change."""
    values = container_settings.settings_snapshot(server_id, 'haproxy')

    def current(key, default=''):
        value = values.get(key)
        return default if value in (None, '', '0') else value

    if engine == 'native':
        # Keep the OCI identity and its installer-recorded mount dormant.
        # Certificate operations use the group directory in Native mode.
        return {'dockerized': '0'}

    # An adopted runtime's owner and lifecycle unit apply to that binding
    # only. A different engine defaults to rootful and no assumed Quadlet.
    previous = dict(engine=current('container_engine', 'docker'), owner=current('container_owner', 'root'),
                    unit=current('container_unit'))
    same_binding = previous['engine'] == engine
    try:
        runtime = containers.validate({
            'engine': engine,
            'owner': current('container_owner', 'root') if same_binding else 'root',
            'unit': current('container_unit') if same_binding and engine == 'podman' else '',
        })
        name = current('container_name') or sql.get_setting(
            'haproxy_container_name', group_id=Server.get_by_id(server_id).group_id)
        containers.name(name)
    except ValueError:
        raise RoxywiValidationError(
            'Save a valid HAProxy container binding in Service Settings before changing installation mode.'
        ) from None
    if not can_change_identity and runtime != previous:
        raise RoxywiPermissionError('A server administrator must change container identities')
    return dict(dockerized='1', container_engine=runtime['engine'], container_owner=runtime['owner'],
                container_unit=runtime['unit'], container_name=current('container_name'),
                certificate_directory=current('certificate_directory') if same_binding and engine == 'podman' else '')


def clear_certificate_directory_on_rebind(server_id, values):
    """Do not transfer a managed mount to a manually changed container identity."""
    previous = container_settings.settings_snapshot(server_id, 'haproxy')
    if previous.get('certificate_directory') in (None, '', '0'):
        return
    defaults = {'container_engine': 'docker', 'container_owner': 'root', 'container_unit': '', 'container_name': ''}

    def identity_value(value, default):
        return default if value in (None, '', '0') else value

    if any(key in values and identity_value(values[key], default) != identity_value(previous.get(key), default)
           for key, default in defaults.items()):
        values['certificate_directory'] = ''
