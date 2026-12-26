from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Owner, Provider, active


def owners(group):
    return {str(row.id): Owner(row.label, url=row.token_endpoint or '', username=row.client_id,
                               identity=row.profile_identity)
            for row in profile_owners.oidc()}


SPEC = Provider('OIDC', 'https', 'password', owners, username=True, system=True)


def exchange(provider, token_endpoint):
    return active('oidc', 1, provider.id, expected=Owner(provider.label, url=token_endpoint,
                                                       username=provider.client_id))
