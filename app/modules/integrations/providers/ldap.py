from app.modules.integrations.provider_profiles import Provider, singleton, active

SPEC = Provider('LDAP', 'tcp_tls', 'password', singleton('LDAPS'), port=636, username=True, system=True)


def connect(ldap, uri, user, password):
    profile = active('ldap', 1)
    if not profile:
        return ldap.initialize(uri), user, password
    settings = profile.settings
    host = settings['host']
    if ':' in host:
        host = f'[{host}]'
    client = ldap.initialize(f"ldaps://{host}:{settings['port']}/")
    client.set_option(ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_DEMAND)
    client.set_option(ldap.OPT_X_TLS_NEWCTX, 0)
    client.set_option(ldap.OPT_NETWORK_TIMEOUT, settings['timeout'])
    return client, settings['username'], profile.credentials['password']
