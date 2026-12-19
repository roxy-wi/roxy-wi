"""Numeric installation targets must reach ID lookup, preserving IP routes."""
import pytest


@pytest.mark.parametrize('service', ['haproxy', 'nginx', 'apache', 'keepalived'])
@pytest.mark.parametrize('target,expected', [('42', 42), ('192.0.2.42', '192.0.2.42'), ('2001:db8::42', '2001:db8::42')])
def test_installation_target_reaches_the_correct_lookup_type(app, service, target, expected):
    adapter = app.url_map.bind('localhost')
    endpoint, values = adapter.match(f'/install/{service}/{target}', method='POST')
    assert endpoint in ('install.install_id', 'install.install_ip')
    assert values == {'service': service, 'server_id': expected}
    assert type(values['server_id']) is type(expected)


@pytest.mark.parametrize('service,engine,version', [
    ('haproxy', 'docker', '3.4.9'),
    ('haproxy', 'podman', '3.4.9'),
    ('nginx', 'native', '3.4.9'),
])
def test_apt_setup_cannot_be_requested_for_other_installations(service, engine, version):
    from app.modules.roxywi.class_models import ServiceInstall
    from app.modules.service.installation import install_service

    body = ServiceInstall(
        servers=[{'id': 42, 'version': version, 'configure_haproxy_apt': True}],
        services={service: {'enabled': True, 'container_engine': engine}},
    )
    with pytest.raises(ValueError, match='APT repository setup requires native HAProxy'):
        install_service(service, body)


def test_apt_setup_needs_an_explicit_boolean():
    from pydantic import ValidationError
    from app.modules.roxywi.class_models import ServerInstall

    assert not ServerInstall(id=42).configure_haproxy_apt
    with pytest.raises(ValidationError):
        ServerInstall(id=42, configure_haproxy_apt='true')
