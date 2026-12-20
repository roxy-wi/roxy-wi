import pytest

from app.modules.db.db_model import ServiceSetting, UserGroups
from app.modules.service import certificates, container_settings


def test_managed_podman_certificates_use_the_mounted_service_directory(product,monkeypatch):
    for setting, value in dict(dockerized='1', container_engine='podman',
                               certificate_directory='/var/lib/roxy-wi/certificates/haproxy').items():
        ServiceSetting.create(server_id=11, service='haproxy', setting=setting, value=value)
    assert container_settings.certificate_directory(product.server,'haproxy')=='/var/lib/roxy-wi/certificates/haproxy'
    calls=[]
    monkeypatch.setattr(certificates,'remote',lambda server,data:calls.append(data) or {'stored':True})
    certificates.store_uploaded_file(product.server.ip,'test.crt','public chain',service='haproxy')
    assert calls[0]['cert_dir']=='/var/lib/roxy-wi/certificates/haproxy'


def test_upload_checks_every_target_and_protected_policy_before_writing(product_client,product,monkeypatch):
    product.server.protected=1;product.server.save()
    UserGroups.update(user_role_id=3).where(UserGroups.user_id==product.admin.user_id).execute()
    monkeypatch.setattr(certificates,'store_uploaded_file',lambda *_a,**_kw:pytest.fail('A protected target was written'))
    response=product_client.post('/service/haproxy/certificates/11/upload',json={'name':'test','cert':'public chain','cert_type':'crt'})
    assert response.status_code==403
    assert response.json['error_code']=='permission_denied'
    assert product_client.post('/service/haproxy/certificates/22/upload',json={'name':'test','cert':'public chain'}).status_code==404


TOOLS_API = '/api/service/haproxy/11/install'
SERVICE_SETTINGS = '/service/settings/haproxy'
GROUP_CERTS = '/etc/ssl/site-certs/'
MANAGED_CERTS = '/var/lib/roxy-wi/certificates/haproxy'
MANAGED_UNIT = 'roxywi-haproxy.service'


def set_group_certificate_path(group_id):
    from app.modules.db.db_model import Setting

    assert Setting.update(value=GROUP_CERTS).where(Setting.param == 'cert_path', Setting.group_id == group_id).execute() == 1


def set_mode(client, engine):
    response = client.put(TOOLS_API, json={'container_engine': engine})
    assert response.status_code == 201, response.text


def deployment(server, *, docker, path):
    config = certificates.deployment_settings(server, 'site.pem', verify_startup=False)
    assert config['docker'] is docker
    assert config['cert_dir'] == path
    return config


def record_managed_install(server):
    from app.modules.service import installation

    # Post-install persistence only; no worker, provisioner or remote connection.
    installation.service_actions_after_install(
        [server.ip], 'haproxy', {'services': {'haproxy': {'container_engine': 'podman'}}})


def save_binding(client, *, container_name='haproxy', dockerized='0'):
    response = client.post(SERVICE_SETTINGS, data={
        'serverSettingsSave': '11', 'serverSettingsDockerized': dockerized, 'serverSettingsRestart': '0',
        'container_engine': 'podman', 'container_owner': 'root', 'container_unit': MANAGED_UNIT,
        'container_name': container_name,
    })
    assert response.status_code == 200, response.text


def test_managed_podman_certificate_directory_survives_native_round_trip(product_client, product, monkeypatch):
    server = product.server
    set_group_certificate_path(server.group_id)
    record_managed_install(server)
    uploads = []

    def store(target, data):
        assert target.server_id == server.server_id and data['operation'] == 'store'
        uploads.append(data['cert_dir'])
        return {'stored': True}

    monkeypatch.setattr(certificates, 'remote', store)

    def verify(*, docker, path):
        settings = deployment(server, docker=docker, path=path)
        response = product_client.post('/service/haproxy/certificates/11/upload', json={
            'name': 'roundtrip', 'cert_type': 'crt', 'cert': 'synthetic public certificate',
        })
        assert response.status_code == 201, response.text
        assert uploads[-1] == path
        return settings

    initial = verify(docker=True, path=MANAGED_CERTS)
    assert initial['container_runtime']['unit'] == MANAGED_UNIT
    set_mode(product_client, 'native')
    verify(docker=False, path=GROUP_CERTS)

    set_mode(product_client, 'podman')
    restored = verify(docker=True, path=MANAGED_CERTS)
    assert restored['container_runtime'] == initial['container_runtime']
    assert restored['container'] == initial['container']

    set_mode(product_client, 'docker')
    verify(docker=True, path=GROUP_CERTS)
    set_mode(product_client, 'podman')
    verify(docker=True, path=GROUP_CERTS)


def test_adopted_container_with_managed_names_keeps_group_certificate_directory(product_client, product):
    server = product.server
    set_group_certificate_path(server.group_id)
    save_binding(product_client, dockerized='1')
    original = deployment(server, docker=True, path=GROUP_CERTS)
    assert original['container_runtime']['unit'] == MANAGED_UNIT

    set_mode(product_client, 'native')
    deployment(server, docker=False, path=GROUP_CERTS)
    set_mode(product_client, 'podman')
    restored = deployment(server, docker=True, path=GROUP_CERTS)
    assert restored['container_runtime'] == original['container_runtime']
    assert restored['container'] == original['container']


def test_manual_rebind_discards_dormant_mount_even_when_original_name_returns(product_client, product):
    server = product.server
    set_group_certificate_path(server.group_id)
    record_managed_install(server)
    original = deployment(server, docker=True, path=MANAGED_CERTS)['container']

    set_mode(product_client, 'native')
    save_binding(product_client, container_name=original)
    set_mode(product_client, 'podman')
    deployment(server, docker=True, path=MANAGED_CERTS)

    set_mode(product_client, 'native')
    save_binding(product_client, container_name='independent-instance')
    save_binding(product_client, container_name=original)
    set_mode(product_client, 'podman')
    deployment(server, docker=True, path=GROUP_CERTS)
