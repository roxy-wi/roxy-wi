import re
from urllib.parse import urlsplit

from app.modules.integrations.provider_profiles import Provider
from app.modules.integrations.providers._channels import owners, post


SPEC = Provider('Mattermost', 'https', 'token', owners('mm'),
                validate=lambda body, values: urlsplit(body.url).path == '/hooks/' and bool(
                    re.fullmatch(r'[A-Za-z0-9_-]+', values['token'])))


def send(connection, channel, message, level, proxy, server_ip, service_id, alert_type):
    attachment = dict(fallback=str(alert_type), color='#51A347' if level == 'info' else '#c20707',
                      text=str(message), author_name='Roxy-WI', title=f'{level} alert',
                      fields=[dict(short=True, title='Level', value=str(level)),
                              dict(short=True, title='Server', value=str(server_ip))])
    post(connection, dict(channel=channel, username='Roxy-WI', attachments=[attachment]),
         path=connection.credentials['token'], proxy=proxy)
