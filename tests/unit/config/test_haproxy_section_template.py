from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest
import yaml

from app.modules.roxywi.class_models import HaproxyConfigRequest


ROLE_DIR = Path(__file__).resolve().parents[3] / 'app/scripts/ansible/roles/haproxy_section'


@pytest.fixture
def render_section():
    environment = Environment(
        loader=FileSystemLoader(str(ROLE_DIR / 'templates')),
        undefined=StrictUndefined,
        trim_blocks=True,
    )
    template = environment.get_template('section.j2')
    role_variables = yaml.safe_load((ROLE_DIR / 'vars/main.yml').read_text(encoding='utf-8'))

    def render(config, *, legacy_nulls=False):
        payload = config.model_dump(mode='json')
        if legacy_nulls:
            payload = {key: 'None' if value is None else value for key, value in payload.items()}
        return template.render(
            **role_variables, config=payload, cert_path='/etc/ssl', service_dir='/etc/haproxy',
        )

    return render


def section_config(section_type='listen', mode='http', **overrides):
    values = {'type': section_type, 'mode': mode, 'name': 'test_plain'}
    if section_type != 'backend':
        values['binds'] = [{'ip': '', 'port': 18080}]
    if section_type != 'frontend':
        values['backend_servers'] = [{
            'server': '192.0.2.12', 'port': 8080, 'port_check': 8080,
            'send_proxy': False, 'backup': False,
        }]
    values.update(overrides)
    return HaproxyConfigRequest(**values)


@pytest.mark.parametrize('section_type', ('listen', 'frontend', 'backend'))
@pytest.mark.parametrize('mode', ('http', 'tcp'))
@pytest.mark.parametrize('legacy_nulls', (False, True), ids=('json-null', 'legacy-None-string'))
def test_sections_without_ssl_render_optional_defaults(render_section, section_type, mode, legacy_nulls):
    config = section_config(section_type, mode, ssl=None)

    rendered = render_section(config, legacy_nulls=legacy_nulls)
    lines = [' '.join(line.split()) for line in rendered.splitlines() if line.strip()]

    assert f'{section_type} test_plain' in lines
    assert f'mode {mode}' in lines
    assert 'None' not in rendered
    assert 'ssl crt' not in rendered
    assert 'ssl verify' not in rendered
    if section_type != 'backend':
        assert 'bind :18080' in lines
    else:
        assert 'bind ' not in rendered
    if section_type != 'frontend':
        assert 'server 192.0.2.12 192.0.2.12:8080 port 8080 maxconn 2000' in lines


@pytest.mark.parametrize('verify_backend', (False, True))
@pytest.mark.parametrize('http2', (False, True))
def test_ssl_certificate_and_backend_verification_are_preserved(render_section, verify_backend, http2):
    config = section_config(
        ssl={'cert': 'test.pem', 'ssl_check_backend': verify_backend}, http2=http2,
    )

    rendered = render_section(config)

    assert 'ssl crt /etc/ssl/test.pem' in rendered
    expected_verification = 'required' if verify_backend else 'none'
    assert f'ssl verify {expected_verification}' in rendered
    assert ('alpn h2,http/1.1' in rendered) is http2


@pytest.mark.parametrize('legacy_nulls', (False, True))
def test_http_acl_without_ssl_uses_host_header(render_section, legacy_nulls):
    config = section_config(
        'frontend',
        acls=[{'acl_if': 1, 'acl_then': 5, 'acl_then_value': 'test_backend', 'acl_value': 'example.com'}],
    )

    rendered = render_section(config, legacy_nulls=legacy_nulls)

    assert 'use_backend test_backend if { hdr_beg(host) -i example.com }' in rendered
    assert 'ssl_fc_sni' not in rendered


def test_listener_without_bind_address_does_not_render_none(render_section):
    rendered = render_section(section_config(binds=[{'port': 18080}]))

    assert 'bind :18080' in rendered
    assert 'None' not in rendered


def test_backend_server_template_handles_absent_server_list(render_section):
    config = section_config(
        'backend', backend_servers=None,
        servers_template={'prefix': 1, 'count': 3, 'servers': 'example.com', 'port': 8080},
    )

    rendered = render_section(config)

    assert 'server-template 1 3 example.com:8080' in rendered
    assert 'None' not in rendered


def test_listener_without_ssl_preserves_enabled_options(render_section):
    config = section_config(
        balance='leastconn',
        health_check={'check': 'httpchk', 'path': '/'},
        servers_check={'check_enabled': True, 'inter': 3000, 'rise': 3, 'fall': 4},
        headers=[{'path': 'http-request', 'method': 'set-header', 'name': 'X-Test', 'value': 'test'}],
        circuit_breaking={'observe': 'layer7', 'error_limit': 5, 'on_error': 'mark-down'},
        option='timeout connect 5s',
    )

    rendered = render_section(config)

    for expected in ('balance leastconn', 'option httpchk', 'check inter 3000 rise 3 fall 4',
                     'http-request set-header X-Test test', 'timeout connect 5s',
                     'default-server observe layer7 error-limit 5 on-error mark-down'):
        assert expected in rendered
    assert 'ssl crt' not in rendered
    assert 'ssl verify' not in rendered
    assert 'None' not in rendered


@pytest.mark.parametrize('domain,expected', [(None, 'localhost'), ('', 'localhost'),
                                            ('example.com', 'example.com'), ('example.com:8080', 'example.com:8080')])
@pytest.mark.parametrize('path,expected_path', [('', '/'), ('/health?ready=1', '/health?ready=1')])
def test_http_checks_always_send_host_and_preserve_the_requested_path(render_section, domain, expected, path, expected_path):
    rendered = render_section(section_config(health_check={'check': 'httpchk', 'domain': domain, 'path': path}))
    lines = [line.strip() for line in rendered.splitlines()]
    assert 'option httpchk' in lines
    assert f'http-check send meth GET uri {expected_path} ver HTTP/1.1 hdr Host {expected}' in lines
    assert 'HTTP/1.0' not in rendered


def test_non_http_health_checks_are_unchanged(render_section):
    rendered = render_section(section_config(health_check={'check': 'ssl-hello-chk', 'path': '/'}))
    assert 'option ssl-hello-chk' in rendered
    assert 'http-check send' not in rendered


@pytest.mark.parametrize('check_enabled', [None, False, True])
@pytest.mark.parametrize('section_checks', [False, True])
def test_stats_server_identity_ipv6_and_health_check_survive_section_generation(render_section, check_enabled, section_checks):
    config = section_config('backend',
        backend_servers=[{'name': 'app-1', 'server': '2001:db8::10', 'port': 1,
                          'port_check': 9000, 'maxconn': 42, 'check_enabled': check_enabled,
                          'send_proxy': True, 'backup': True}],
        servers_check={'check_enabled': section_checks, 'inter': 3000, 'rise': 3, 'fall': 4})
    rendered = render_section(config)
    line = next(line.strip() for line in rendered.splitlines() if line.strip().startswith('server '))
    assert line.startswith('server app-1 [2001:db8::10]:1 port 9000 ')
    assert 'maxconn 42 send-proxy backup' in line
    assert ('no-check' in line) is (check_enabled is False)
    assert ('check inter 3000 rise 3 fall 4' in line) is (section_checks and check_enabled is not False)
    assert ('check' in line.split()) is (check_enabled is not False and (section_checks or check_enabled is True))


def test_tls_termination_does_not_enable_tls_to_plain_servers(render_section):
    config = section_config(
        binds=[{'port': 443}], ssl={'cert': 'web.pem', 'backend_tls': False}, http2=True,
    )
    rendered = render_section(config)
    assert 'ssl crt /etc/ssl/web.pem' in rendered and 'alpn h2,http/1.1' in rendered
    assert 'ssl verify' not in rendered
    assert '192.0.2.12:8080' in rendered


def test_backend_tls_without_an_incoming_certificate(render_section):
    rendered = render_section(section_config(ssl={'cert': '', 'backend_tls': True, 'ssl_check_backend': True}))
    assert 'ssl crt' not in rendered
    assert 'ssl verify required' in rendered


@pytest.mark.parametrize('cert', [None, {'cert': 'front.pem'}])
def test_host_match_direction_and_default_backend(render_section, cert):
    rendered = render_section(section_config(
        'frontend', ssl=cert, backends='fallback',
        acls=[
            {'acl_if': 1, 'acl_value': 'shop.', 'acl_then': 5, 'acl_then_value': 'store'},
            {'acl_if': 2, 'acl_value': '.example.com', 'acl_then': 5, 'acl_then_value': 'web'},
            {'acl_if': 6, 'acl_value': '192.0.2.10', 'acl_then': 4},
            {'acl_if': 3, 'acl_value': '/status', 'acl_then': 6, 'acl_then_value': 'status 200'},
            {'acl_if': 4, 'acl_value': '/v1', 'acl_then': 7, 'acl_then_value': 'X-Version 1'},
        ],
    ))
    lines = [line.strip() for line in rendered.splitlines()]
    assert 'use_backend store if { hdr_beg(host) -i shop. }' in lines
    assert 'use_backend web if { hdr_end(host) -i .example.com }' in lines
    assert 'http-request deny if { src 192.0.2.10 }' in lines
    assert 'http-request return status 200 if { path_beg -i /status }' in lines
    assert 'http-request set-header X-Version 1 if { path_end -i /v1 }' in lines
    assert 'default_backend fallback' in lines


@pytest.mark.parametrize('host,endpoint', [('example.org', 'example.org:8080'), ('2001:db8::1', '[2001:db8::1]:8080')])
def test_named_server_template_honors_tls_checks_and_balance(render_section, host, endpoint):
    config = section_config(
        'backend', balance='url_param userid', ssl={'cert': '', 'backend_tls': True},
        servers_template={'prefix': 'web', 'count': 3, 'servers': host, 'port': 8080},
        servers_check={'check_enabled': True},
    )
    rendered = render_section(config)
    assert 'balance url_param userid' in rendered
    server = next(line.strip() for line in rendered.splitlines() if 'server-template' in line)
    assert server.startswith(f'server-template web 3 {endpoint} ')
    assert 'check inter' in server and 'ssl verify required' in server
    assert 'server 192.0.2.12' not in rendered


def test_cookie_and_headers_render_without_placeholders(render_section):
    rendered = render_section(section_config(
        headers=[{'path': 'http-response', 'method': 'del-header', 'name': 'X-Old'}],
        cookie={'name': 'sid', 'domain': 'example.org', 'rewrite': 'insert', 'prefix': '',
                'dynamic': 'dynamic', 'dynamic_key': 'test', 'nocache': 'nocache', 'postonly': ''},
        option='timeout server 10s\r\nretries 2',
    ))
    lines = [line.strip() for line in rendered.splitlines()]
    assert 'http-response del-header X-Old' in lines
    assert 'cookie sid domain example.org insert nocache dynamic' in lines
    assert 'dynamic-cookie-key test' in lines
    assert 'timeout server 10s' in lines and 'retries 2' in lines
