import json

from app.modules.integrations.provider_profiles import Provider
from app.modules.integrations.providers._channels import owners, post


SPEC = Provider('Slack', 'https', 'token', owners('slack'),
                url='https://slack.com/api/chat.postMessage')


def send(connection, channel, message, level, proxy):
    payload = dict(channel='#' + channel.lstrip('#'), text=f'{level}: {message}')
    response = post(connection, payload, bearer=True, proxy=proxy)
    if json.loads(response).get('ok') is not True:
        raise ValueError('Slack rejected message')
