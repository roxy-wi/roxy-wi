from app.modules.integrations.provider_profiles import Provider, singleton, active

SPEC = Provider('Roxy-WI License', 'https', 'token', singleton('roxy-wi.org'),
                url='https://roxy-wi.org/user/license', system=True)


def options():
    profile = active('license', 1)
    if not profile:
        return None
    return dict(json={'license': profile.credentials['token']},
                timeout=profile.settings['timeout'], allow_redirects=False)
