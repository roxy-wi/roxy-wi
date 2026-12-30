import pytest
from app.modules.integrations.rabbitmq_settings import RabbitConnectionSettings
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_rabbitmq_profile_parameters(product, monkeypatch):
    monkeypatch.setenv('ROXYWI_RABBITMQ_VHOST', 'jobs')
    monkeypatch.setenv('ROXYWI_RABBITMQ_HOST', 'local')
    disable = bind('rabbitmq', host='broker.example.test', username='worker')
    settings = RabbitConnectionSettings.load()
    params = settings.parameters()
    assert (params.host, params.port, params.virtual_host) == ('broker.example.test', 5671, 'jobs')
    assert params.ssl_options.server_hostname == params.host
    assert params.credentials.password == 'synthetic-secret'
    assert 'synthetic-secret' not in repr(settings)
    from app.modules.operations.queue import OperationQueueSettings
    from app.modules.integrations.rabbitmq_consumer import RabbitConsumerSettings, ServiceEventConsumer
    from app.modules.integrations.service_commands import RabbitPublisherSettings
    assert OperationQueueSettings.load().parameters().ssl_options.server_hostname == params.host
    assert RabbitPublisherSettings.load().tls.server_hostname == params.host
    assert ServiceEventConsumer(RabbitConsumerSettings.load())._parameters().ssl_options.server_hostname == params.host
    assert RabbitConnectionSettings.load(local_only=True).host == 'local'
    disable()
    with pytest.raises(RoxywiConflictError):
        RabbitConnectionSettings.load()
