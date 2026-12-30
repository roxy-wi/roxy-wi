"""Opt-in HTTPS consumers use one reviewed URL and one immutable revision."""
import http.client
import json
import socket
from time import monotonic
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.modules.db import connection_profiles as store
from app.modules.integrations import connection_profiles as profiles, connection_transport as transport
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiValidationError
from app.modules.service import network_probe


class ProfileRef(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    profile_id: int = Field(gt=0)
    revision: int = Field(gt=0)


def choices(group_id, *, compatible=None):
    """Expose only the selection metadata, without decrypting credentials."""
    items = []
    for row in store.list_visible(group_id):
        if not row.enabled:
            continue
        settings = json.loads(row.settings)
        if (settings['transport'] == 'https' and not settings.get('purpose')
                and (compatible is None or compatible(settings))):
            items.append(dict(profile_id=row.id, revision=row.revision, name=row.name, url=settings['url']))
    return items


def _check(connection, reference, url):
    if connection.revision != reference['revision']:
        raise RoxywiConflictError('Connection profile changed. Review the current revision.')
    if connection.settings.get('purpose') or connection.settings['transport'] != 'https' or connection.settings['url'] != url:
        raise RoxywiValidationError('Select an HTTPS profile matching the exact destination URL')
    return connection


def bind(reference, url, group_id, consumer, consumer_id):
    """Run inside the consumer write transaction so a mismatch rolls back both writes."""
    connection = profiles.bind_use(reference['profile_id'], int(group_id), consumer=consumer, consumer_id=consumer_id)
    return _check(connection, reference, url)


def release(reference, group_id, consumer, consumer_id):
    if reference:
        profiles.unbind_use(reference['profile_id'], int(group_id), consumer=consumer, consumer_id=consumer_id)


def resolve(reference, url, group_id):
    connection = profiles.resolve(reference['profile_id'], int(group_id), revision=reference['revision'])
    return _check(connection, reference, url)


def request(connection, *, method, headers, check_address, body=None, max_bytes=0):
    """Send only to validated numeric peers, preserving the original TLS name and path."""
    settings = connection.settings
    if settings['transport'] != 'https' or method not in ('GET', 'POST'):
        raise RoxywiValidationError('Expected an HTTPS GET or POST')
    parts = urlsplit(settings['url'])
    if (parts.scheme != 'https' or parts.hostname != settings['host']
            or (parts.port or 443) != settings['port'] or parts.query or parts.fragment):
        raise RoxywiValidationError('Inconsistent HTTPS destination')
    outgoing = transport.http_headers(settings, connection.credentials)
    if settings['auth'] == 'api_key':
        reserved = {key.lower() for key in headers} | {'user-agent', 'accept-encoding', 'transfer-encoding'}
        if settings['header_name'].lower() in reserved:
            raise RoxywiValidationError('The API key header conflicts with a required HTTP header')
    outgoing.update(headers)
    deadline = monotonic() + settings['timeout']
    addresses = []
    for value in network_probe.resolve(settings['host'], deadline=deadline):
        ip = network_probe.address(value)
        check_address(ip)
        family = socket.AF_INET6 if ':' in ip else socket.AF_INET
        addresses.append((family, (ip, settings['port'])))
    if not addresses or monotonic() >= deadline:
        raise TimeoutError('No destination resolved within the connection timeout')
    with transport.bounded_stream(settings, connection.credentials, deadline, addresses=addresses) as stream:
        client = http.client.HTTPConnection(settings['host'], settings['port'], timeout=settings['timeout'])
        client.auto_open = False
        client.sock = stream
        try:
            client.request(method, parts.path or '/', body=body, headers=outgoing)
            with client.getresponse() as response:
                if not max_bytes or response.status != 200:
                    return response.status, b''
                if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                    raise RoxywiValidationError('Expected uncompressed HTTPS content')
                content = response.read(max_bytes + 1)
                if len(content) > max_bytes:
                    raise RoxywiValidationError('HTTPS response exceeded its size limit')
                if response.length:
                    raise RoxywiValidationError('Incomplete HTTPS response')
                return response.status, content
        finally:
            client.close()
