from urllib.parse import quote

from app.modules.integrations.provider_profiles import Provider, singleton

SPEC = Provider('Roxy-WI Version', 'https', '', singleton('roxy-wi.org'),
                url='https://roxy-wi.org/version/', system=True)


def check(profile, service, current, proxies):
    import requests
    params = dict(timeout=profile.settings['timeout'], allow_redirects=False, proxies=proxies)
    result = requests.get(SPEC.url + 'get/' + quote(service, safe=''), **params)
    if not 200 <= result.status_code < 300:
        return ''
    if service == 'roxy-wi':
        requests.get(SPEC.url + 'send/' + quote(str(current), safe=''), **params)
    return result.content.decode('utf-8')
