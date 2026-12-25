from __future__ import annotations

import os
from dataclasses import dataclass, field

import pika

import app.modules.db.sql as sql


@dataclass(frozen=True)
class RabbitConnectionSettings:
    host: str
    port: int
    vhost: str
    username: str
    password: str = field(repr=False)
    tls: object | None = field(default=None, repr=False)

    @classmethod
    def load(cls, *, local_only=False) -> 'RabbitConnectionSettings':
        """Load the existing Roxy-WI RabbitMQ settings with optional container overrides."""
        def setting(env_name: str, db_name: str, default: str = '') -> str:
            if env_name in os.environ:
                return os.environ[env_name]
            database_value = sql.get_setting(db_name)
            return str(database_value if database_value is not None else default)

        from app.modules.integrations.provider_profiles import active
        from app.modules.integrations.connection_transport import tls_context
        profile = None if local_only else active('rabbitmq', 1)
        if profile:
            data = profile.settings
            return cls(host=data['host'], port=data['port'], username=data['username'],
                       password=profile.credentials['password'],
                       vhost=setting('ROXYWI_RABBITMQ_VHOST', 'rabbitmq_vhost', '/'),
                       tls=pika.SSLOptions(tls_context(profile.credentials), data['host']))

        return cls(
            host=setting('ROXYWI_RABBITMQ_HOST', 'rabbitmq_host', '127.0.0.1'),
            port=int(setting('ROXYWI_RABBITMQ_PORT', 'rabbitmq_port', '5672')),
            vhost=setting('ROXYWI_RABBITMQ_VHOST', 'rabbitmq_vhost', '/'),
            username=setting('ROXYWI_RABBITMQ_USER', 'rabbitmq_user', 'roxy-wi'),
            password=setting('ROXYWI_RABBITMQ_PASSWORD', 'rabbitmq_password'),
        )

    def parameters(self) -> pika.ConnectionParameters:
        return pika.ConnectionParameters(
            host=self.host,
            port=self.port,
            virtual_host=self.vhost,
            credentials=pika.PlainCredentials(self.username, self.password),
            ssl_options=self.tls,
            heartbeat=30,
            blocked_connection_timeout=30,
        )
