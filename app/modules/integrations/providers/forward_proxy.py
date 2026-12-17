import re
from urllib.parse import urlsplit

from app.modules.integrations.provider_profiles import Provider, singleton, active


def valid(body, credentials):
    return not urlsplit(body.url).path.strip('/') and bool(
        re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?', body.url))


SPEC = Provider('HTTPS Proxy', 'https', '', singleton('HTTPS Proxy'), system=True, validate=valid)


def url(local):
    selected = active('forward_proxy', 1)
    return selected.settings['url'].rstrip('/') if selected else local
