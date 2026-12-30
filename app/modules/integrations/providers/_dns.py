"""Certbot keeps its own propagation policy and credential file format."""
from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Owner, Provider


def dns_spec(name, label, url, *, username=False):
    def owners(group):
        return {str(row.id): Owner(row.name, identity=row.profile_identity) for row in profile_owners.dns(name, group)}

    return Provider(label, 'https', 'token', owners, url=url, username=username,
                    changed=profile_owners.invalidate_dns)
