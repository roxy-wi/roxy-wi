"""Bind native clients to an explicit profile revision in the owning group."""
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from pkgutil import iter_modules
from typing import Callable

from flask import g, has_request_context

from app.modules.common.execution_context import group_id as execution_group
from app.modules.db import connection_profiles as store
from app.modules.integrations import providers, connection_profiles as profiles
from app.modules.integrations.connection_errors import ProfileConflictError, ProfileValidationError
from app.modules.roxywi.exception import RoxywiPermissionError


@dataclass(frozen=True)
class Owner:
    label: str
    url: str = ''
    host: str = ''
    port: int = 0
    username: str = ''
    identity: str | None = None


@dataclass(frozen=True)
class Provider:
    label: str
    transport: str
    secret: str
    owners: Callable
    url: str = ''
    port: int = 443
    system: bool = False
    tls_options: bool = False
    username: bool = False
    validate: Callable | None = None
    changed: Callable | None = None
    owns_server: bool = False
    http_stats: bool = False


@lru_cache(maxsize=1)
def registry():
    return {entry.name: import_module(f'{providers.__name__}.{entry.name}').SPEC
            for entry in iter_modules(providers.__path__) if not entry.name.startswith('_')}


def group(*, system=False):
    """Use a supplied execution/request scope, never an implicit tenant."""
    value = execution_group.get()
    if value is None and has_request_context():
        value = (getattr(g, 'user_params', None) or {}).get('group_id')
    if value is None and system:
        return 1
    try:
        if isinstance(value, bool) or int(value) < 1:
            raise ValueError
        return int(value)
    except (TypeError, ValueError):
        raise RoxywiPermissionError('An owning group is required for provider profiles') from None


def _invalid():
    raise ProfileValidationError('invalid_profile', 'Invalid provider, owner or connection settings')


def validate(body, secrets):
    spec = registry().get(body.purpose)
    if not spec or body.transport != spec.transport or body.auth != 'none':
        _invalid()
    if body.transport != 'https' and any(c in body.host for c in (';', ',', '[', ']', '=', '"')):
        _invalid()
    if spec.system and body.group_id != 0:
        _invalid()
    if spec.url and body.url != spec.url:
        _invalid()
    if spec.transport != 'https' and body.url:
        _invalid()
    if bool(body.username) != spec.username or (spec.secret and not secrets.get(spec.secret)):
        _invalid()
    allowed = {spec.secret}
    if spec.tls_options:
        allowed.update(('ca_pem', 'client_cert_pem', 'client_key_pem'))
    if any(v and k not in allowed for k, v in secrets.items()):
        _invalid()
    if spec.validate and not spec.validate(body, secrets):
        _invalid()


def _allowed(spec, group_id, role):
    return int(role) in (1, 2) and (not spec.system or (int(role) == 1 and group_id == 1))


def available(group_id, role):
    return {name: dict(label=spec.label, transport=spec.transport, port=spec.port, url=spec.url,
                       secret=spec.secret, username=spec.username, system=spec.system, tls=spec.tls_options)
            for name, spec in registry().items() if _allowed(spec, int(group_id), role)}


def _ref(row):
    return dict(profile_id=row.profile_id, revision=row.pinned_revision, assignment_id=row.assignment_id) if row else None


def catalog(group_id, role):
    group_id = int(group_id)
    current = {(r.consumer, r.consumer_id): _ref(r) for r in store.bindings(group_id)}
    result = []
    for key in available(group_id, role):
        owners = registry()[key].owners(group_id)
        consumer = 'native_' + key
        for owner_id, item in owners.items():
            result.append(dict(provider=key, owner=str(owner_id), label=item.label,
                               owner_identity=item.identity, current=current.get((consumer, str(owner_id)))))
        # Orphaned references can be released without resolving the deleted object.
        for (kind, owner), ref in current.items():
            if kind == consumer and owner not in owners:
                result.append(dict(provider=key, owner=owner, label='#' + owner, owner_identity=None,
                                   current=ref, orphan=True))
    return dict(bindings=result)


def _matches(key, owner, connection):
    settings = connection.settings
    if settings.get('purpose') != key or any(
            getattr(owner, field) and getattr(owner, field) != settings[field]
            for field in ('host', 'port', 'username', 'url')):
        _invalid()


def _reference(value, *, current=False):
    if value is None:
        return None
    fields = {'profile_id', 'revision', 'assignment_id'} if current else {'profile_id', 'revision'}
    if not (isinstance(value, dict) and set(value) == fields
            and all(type(value[k]) is int and value[k] > 0 for k in ('profile_id', 'revision'))):
        _invalid()
    if current and not (isinstance(value['assignment_id'], str) and len(value['assignment_id']) == 32):
        _invalid()
    return value


def assign(data, group_id, role):
    group_id = int(group_id)
    if not isinstance(data, dict) or set(data) != {'provider', 'owner', 'owner_identity', 'current', 'profile'}:
        _invalid()
    key, owner = data['provider'], data['owner']
    if not isinstance(key, str) or not isinstance(owner, str) or not 1 <= len(owner) <= 128:
        _invalid()
    spec = registry().get(key)
    if not spec or not _allowed(spec, group_id, role):
        raise RoxywiPermissionError('Cannot manage provider')
    current, new = _reference(data['current'], current=True), _reference(data['profile'])
    kind = 'native_' + key
    with profiles.write_transaction(group_id=group_id):
        # The group lock also serializes owner lifecycle writes; the database
        # owner query additionally locks the selected row on MySQL.
        item = spec.owners(group_id).get(owner)
        if item is None and new is not None and data['owner_identity'] is None:
            _invalid()
        if data['owner_identity'] != (item.identity if item else None) or (item and not item.identity):
            raise ProfileConflictError('stale_revision', 'Reload the integration')
        row = store.binding(group_id, kind, owner, lock=True)
        if _ref(row) != current:
            raise ProfileConflictError('stale_revision', 'Reload the integration')
        if row and int(role) != 1 and profiles.get(row.profile_id, group_id, lock=True).group_id == 0:
            raise RoxywiPermissionError('Only the root administrator may detach shared credentials')
        previous = {k: current[k] for k in ('profile_id', 'revision')} if current else None
        if new == previous:
            return dict(status='unchanged')
        if new:
            if not item:
                _invalid()
            profile = profiles.get(new['profile_id'], group_id, lock=True)
            if profile.group_id == 0 and int(role) != 1:
                raise RoxywiPermissionError('Only the root administrator may assign shared credentials')
            connection = profiles.bind_use(profile.id, group_id, consumer=kind, consumer_id=owner)
            if connection.revision != new['revision']:
                raise ProfileConflictError('stale_revision', 'Review the latest profile')
            _matches(key, item, connection)
            if not row or row.pinned_revision != connection.revision:
                store.pin(group_id, kind, owner, connection.revision)
        elif row:
            profiles.unbind_use(row.profile_id, group_id, consumer=kind, consumer_id=owner,
                                assignment_id=row.assignment_id)
        if item and spec.changed:
            spec.changed(group_id, owner)
    return dict(status='saved')


def active(key, group_id, owner='default', *, expected=None):
    """Only absence selects local settings. Disabled or mismatched bindings fail closed."""
    row = store.binding(int(group_id), 'native_' + key, str(owner))
    if row is None:
        return None
    if not row.pinned_revision:
        _invalid()
    result = profiles.resolve(row.profile_id, int(group_id), revision=row.pinned_revision)
    _matches(key, expected or Owner(''), result)
    return result


def release(key, group_id, owner):
    kind = 'native_' + key
    row = store.binding(group_id, kind, str(owner), lock=True)
    if row:
        profiles.unbind_use(row.profile_id, int(group_id), consumer=kind, consumer_id=str(owner),
                            assignment_id=row.assignment_id)



def singleton(label):
    return lambda _group: {'default': Owner(label, identity='singleton')}
