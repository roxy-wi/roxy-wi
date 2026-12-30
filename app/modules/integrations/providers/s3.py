from urllib.parse import urlsplit

from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Provider, Owner, active
from app.modules.service.backup_scheduler import ensure_editable


def owners(group):
    from app.modules.service.backup_transfer import endpoint_url
    result = {}
    for row in profile_owners.backup_rows('s3', group):
        try:
            url = endpoint_url(row.s3_server)
        except ValueError:
            continue
        if url.startswith('https://'):
            result[str(row.id)] = Owner(f'{row.bucket} · #{row.id}', url=url, identity=row.profile_identity)
    return result


SPEC = Provider('S3', 'https', 'password', owners, username=True,
                validate=lambda body, _: urlsplit(body.url).path == '',
                changed=lambda _group, owner: ensure_editable('s3', int(owner)))


def credentials(config, url):
    if getattr(config, 'id', None):
        from app.modules.db.server import get_server
        server = get_server(int(config.server_id))
        connection = active('s3', server.group_id, config.id, expected=Owner('', url=url))
        if connection:
            return connection.settings['username'], connection.credentials['password']
    return config.access_key, config.secret_key
