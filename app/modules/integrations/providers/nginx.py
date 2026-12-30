from app.modules.integrations.provider_profiles import Provider
from app.modules.integrations.providers._servers import owners

SPEC = Provider('NGINX HTTP Stats', 'tcp', 'password', owners,
                username=True, owns_server=True, http_stats=True, port=8080)
