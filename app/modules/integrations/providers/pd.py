from app.modules.integrations.provider_profiles import Provider
from app.modules.integrations.providers._channels import owners, post


SPEC = Provider('PagerDuty', 'https', 'token', owners('pd'),
                url='https://events.pagerduty.com/v2/enqueue')


def send(connection, channel, message, level, proxy, server_ip, service_id, alert_type):
    dedup = f'{server_ip} {service_id} {alert_type}' if server_ip else f'{level}: {message}'
    event = dict(routing_key=connection.credentials['token'], dedup_key=dedup,
                 event_action='resolve' if level == 'info' else 'trigger')
    if event['event_action'] == 'trigger':
        event['payload'] = dict(summary=message, source='Roxy-WI', severity=level,
                                custom_details={'server': server_ip, 'alert': message})
    post(connection, event, proxy=proxy)
