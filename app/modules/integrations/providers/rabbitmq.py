from app.modules.integrations.provider_profiles import Provider, singleton

SPEC = Provider('RabbitMQ', 'tcp_tls', 'password', singleton('AMQPS'), system=True,
                username=True, port=5671, tls_options=True)
