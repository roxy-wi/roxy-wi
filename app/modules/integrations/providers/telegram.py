import json
import re

from app.modules.integrations.provider_profiles import Provider
from app.modules.integrations.providers._channels import owners, post


SPEC = Provider('Telegram', 'https', 'token', owners('telegram'),
                url='https://api.telegram.org/',
                validate=lambda body, values: bool(re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', values['token'])))


def send(connection, channel, message, level, proxy):
    token = connection.credentials['token']
    payload = dict(chat_id=channel, text=f'{level}: {message}')
    response = post(connection, payload, path=f'bot{token}/sendMessage', proxy=proxy)
    if json.loads(response).get('ok') is not True:
        raise ValueError('Telegram rejected message')
