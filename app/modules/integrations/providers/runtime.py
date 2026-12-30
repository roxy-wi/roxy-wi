from app.modules.integrations.provider_profiles import Provider, Owner, active
from app.modules.integrations.providers._servers import owners

SPEC = Provider('HAProxy Runtime API', 'tcp', '', owners, port=1999, owns_server=True)


def settings(node, port, options):
    selected = active('runtime', node.group_id, node.server_id, expected=Owner('', host=node.ip))
    if not selected:
        return port, options
    timeout = min(float(options.get('timeout', 10)), selected.settings['timeout'])
    return selected.settings['port'], dict(options, timeout=timeout)
