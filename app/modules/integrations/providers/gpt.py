from app.modules.integrations.provider_profiles import Provider, singleton
from app.modules.roxywi.exception import RoxywiConflictError

SPEC = Provider('Roxy-WI GPT', 'https', 'token', singleton('roxy-wi.org'),
                url='https://roxy-wi.org/api/gpt', system=True)


def ask(profile, prompt, proxies):
    import requests
    try:
        secret = profile.credentials['token']
        response = requests.post(SPEC.url, proxies=proxies, timeout=profile.settings['timeout'],
                                 allow_redirects=False, json={'prompt': prompt, 'license': secret})
        if 200 <= response.status_code < 300:
            text = response.json().get('response')
            if isinstance(text, str) and secret not in text:
                return text
    except (requests.RequestException, ValueError, AttributeError):
        pass
    raise RoxywiConflictError('GPT service unavailable')
