"""Channel assignments use the saved group, not a group provided by a sender."""
import ipaddress
import json
from dataclasses import replace

import requests

from app.modules.db import profile_owners
from app.modules.integrations import profile_https
from app.modules.integrations.provider_profiles import Owner, active


def owners(key):
    return lambda group: {str(r.id): Owner(r.chanel_name, identity=r.profile_identity) for r in profile_owners.channels(key, group)}


def deliver(row, key, sender, *, expected_group=None):
    from app.modules.tools.alerting import NotificationDeliveryError
    if row is None or not getattr(row, 'id', None):
        return False
    try:
        if expected_group is not None and int(row.group_id) != int(expected_group):
            raise ValueError('Channel group mismatch')
        connection = active(key, row.group_id, row.id)
        if not connection:
            return False
        sender(connection, row.chanel_name)
        return True
    except Exception:
        # Remote libraries may include the URL, request, token or response in errors.
        raise NotificationDeliveryError('Notification delivery failed') from None


def _mattermost_address(ip):
    from app.modules.service.network_probe import address
    address(ip, loopback=False)


def _public(ip):
    if not ipaddress.ip_address(ip).is_global:
        raise ValueError('Expected a public notification endpoint')


def post(connection, payload, *, path=None, bearer=False, proxy=None):
    url = connection.settings['url']
    headers = {'Content-Type': 'application/json'}
    if path:
        url = url.rstrip('/') + '/' + path.lstrip('/')
    if bearer:
        headers['Authorization'] = 'Bearer ' + connection.credentials['token']
    body = json.dumps(payload).encode('utf-8')
    if proxy and proxy != 'None':
        # The configured forward proxy owns DNS in this mode. Keep TLS verification on.
        with requests.post(url, headers=headers, data=body, timeout=connection.settings['timeout'],
                           allow_redirects=False, stream=True, proxies={'https': proxy}) as response:
            if not 200 <= response.status_code < 300:
                raise ValueError('Notification rejected')
            raw = response.raw.read(65537, decode_content=True)
            if len(raw) > 65536:
                raise ValueError('Oversized notification response')
            return raw
    request = replace(connection, settings=dict(connection.settings, url=url))
    status, raw = profile_https.request(request, method='POST', headers=headers, body=body,
                                       max_bytes=65536, check_address=_mattermost_address
                                       if connection.settings.get('purpose') == 'mm' else _public)
    if not 200 <= status < 300:
        raise ValueError('Notification rejected')
    return raw
