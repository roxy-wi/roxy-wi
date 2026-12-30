from urllib.parse import urlsplit
from app.modules.integrations.provider_profiles import Provider, singleton, active
from app.modules.roxywi.exception import RoxywiPublicError


SPEC = Provider('Let’s Encrypt ARI', 'https', '', singleton('ARI'),
                url='https://acme-v02.api.letsencrypt.org/directory', system=True)


def options():
    try:
        profile = active('ari', 1)
    except RoxywiPublicError:
        raise ValueError('ARI profile unavailable') from None
    return (dict(timeout=profile.settings['timeout'], allow_redirects=False)
            if profile else dict(timeout=(5, 15)))


def validate(url, params):
    if 'allow_redirects' in params:
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc != urlsplit(SPEC.url).netloc or parts.query or parts.fragment:
            raise ValueError('Unexpected ARI origin')
