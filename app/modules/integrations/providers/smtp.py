from flask import has_request_context

from app.modules.common.execution_context import group_id as execution_group
from app.modules.integrations.provider_profiles import Provider, singleton, active, group
from app.modules.integrations.connection_transport import tls_context


SPEC = Provider('SMTP', 'tcp_tls', 'password', singleton('SMTP'), username=True,
                port=587, tls_options=True)


def send(msg):
    from smtplib import SMTP, SMTP_SSL
    # Existing unscoped system callers can still use their legacy SMTP
    # settings, but they must never implicitly select a tenant profile.
    if execution_group.get() is None and not has_request_context():
        return False
    profile = active('smtp', group())
    if not profile:
        return False
    options = profile.settings
    context = tls_context(profile.credentials)
    implicit = options['port'] == 465
    client = SMTP_SSL if implicit else SMTP
    params = {'context': context} if implicit else {}
    with client(options['host'], options['port'], timeout=options['timeout'], **params) as smtp:
        if not implicit:
            smtp.starttls(context=context)
        smtp.login(options['username'], profile.credentials['password'])
        smtp.send_message(msg)
    return True
