from urllib.parse import urlsplit

from app.modules.integrations.provider_profiles import Provider, singleton, active

SPEC = Provider('ACME', 'https', '', singleton('ACME'), system=True,
                validate=lambda body, _: urlsplit(body.url).path.endswith('/directory'))


def directory(test):
    profile = active('acme', 1)
    if profile and not test:
        return profile.settings['url']
    return None
