from pathlib import Path

import pytest

from app.modules.common import common
from app.modules.config import common as cfg
from app.modules.service import backup_transfer
from app.modules.db.db_model import Server
from app.modules.config import config as config_mod


@pytest.mark.parametrize('address', ['2001:db8::1', '2001:DB8:0:1::2', '::ffff:192.0.2.40'])
def test_ipv6_server_literal_retained(address):
    assert common.is_ip_or_dns(address) == address


@pytest.mark.parametrize('address', ['2001:db8::1%eth0', '2001:db8::1%invalid;arg', '[2001:db8::1]',
                                      '2001:db8:::1', '2001:db8::1;other'])
def test_invalid_or_scoped_ipv6_not_accepted(address):
    assert common.is_ip_or_dns(address) == ''


def test_ipv6_baseline_and_backup_names_preserve_identity(product, monkeypatch):
    folder = product.root / 'saved-configs'
    folder.mkdir()
    monkeypatch.setattr(cfg, 'get_config_dir', lambda _: str(folder))
    own, other = '2001:db8::1', '2001:db8:1::'
    Server.update(ip=own).where(Server.server_id == product.server.server_id).execute()
    Server.update(ip=other).where(Server.server_id == product.other.server_id).execute()
    own_config = Path(cfg.generate_config_path('haproxy', own))
    other_config = Path(cfg.generate_config_path('haproxy', other))
    own_config.write_text('global\n', encoding='utf-8')
    other_config.write_text('global\n', encoding='utf-8')
    assert cfg.resolve_config_baseline('haproxy', own, str(own_config)) == str(own_config)
    with pytest.raises(ValueError):
        cfg.resolve_config_baseline('haproxy', own, str(other_config))
    assert backup_transfer.owns_file(own_config.name, own, [own, other])
    assert not backup_transfer.owns_file(other_config.name, own, [own, other])


def test_ipv6_config_viewer_does_not_discard_address(product_client, product, monkeypatch):
    address = '2001:db8::11'
    Server.update(ip=address).where(Server.server_id == product.server.server_id).execute()
    calls = []
    def download(target, local, **kwargs):
        calls.append(str(target))
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        Path(local).write_text('global\n', encoding='utf-8')
    monkeypatch.setattr(config_mod, 'get_config', download)
    response = product_client.post('/config/haproxy/show', json={'serv': address, 'config_file_name': '/etc/haproxy/haproxy.cfg'})
    assert response.status_code == 200
    assert calls == [address]


def test_ipv6_saved_versions_and_backup_selection(product, monkeypatch):
    from app.modules.roxywi import common as roxywi_common
    from types import SimpleNamespace
    folder = product.root / 'saved-files'
    folder.mkdir()
    monkeypatch.setattr(cfg, 'get_config_dir', lambda _: str(folder))
    own, other = '2001:db8::1', '2001:db8:1::'
    Server.update(ip=own).where(Server.server_id == product.server.server_id).execute()
    Server.update(ip=other).where(Server.server_id == product.other.server_id).execute()
    own_config = Path(cfg.generate_config_path('haproxy', own))
    other_config = Path(cfg.generate_config_path('haproxy', other))
    own_config.write_text('global\n', encoding='utf-8')
    other_config.write_text('global\n', encoding='utf-8')
    monkeypatch.setattr(backup_transfer, 'GetConfigVar', lambda:
                        SimpleNamespace(get_config_var=lambda _sec, key: str(folder)
                            if key == 'haproxy_save_configs_dir' else str(product.root / 'not-present')))
    selected, _ = backup_transfer.source_files(Server.get_by_id(product.server.server_id))
    assert selected == {'hap_config': [own_config]}
    assert roxywi_common.get_files(str(folder), 'cfg', own) == [own_config.name]
    with pytest.raises(ValueError):
        cfg.generate_config_path('haproxy', 'not an address')


@pytest.mark.parametrize('ipv4_registered', [True, False])
def test_legacy_ipv6_prefix_cannot_claim_ipv4_configs(product, monkeypatch, ipv4_registered):
    from types import SimpleNamespace
    folder = product.root / 'saved-files'
    folder.mkdir()
    ipv6, ipv4 = '::192.0.2.40', '192.0.2.40'
    Server.update(ip=ipv6).where(Server.server_id == product.server.server_id).execute()
    Server.update(ip=ipv4 if ipv4_registered else '192.0.2.41').where(Server.server_id == product.other.server_id).execute()
    monkeypatch.setattr(cfg, 'get_config_dir', lambda _: str(folder))
    monkeypatch.setattr(backup_transfer, 'GetConfigVar', lambda:
                        SimpleNamespace(get_config_var=lambda _sec, key: str(folder)
                            if key == 'haproxy_save_configs_dir' else str(product.root / 'not-present')))
    v6 = Path(cfg.generate_config_path('haproxy', ipv6))
    v4 = Path(cfg.generate_config_path('haproxy', ipv4))
    v6.write_bytes(b'global\n')
    v4.write_bytes(b'global\n')
    if ipv4_registered:
        selected, _ = backup_transfer.source_files(Server.get_by_id(product.other.server_id))
        assert selected == {'hap_config': [v4]}
    selected, _ = backup_transfer.source_files(Server.get_by_id(product.server.server_id))
    assert selected == {'hap_config': [v6]}


def test_view_and_restore_use_registered_ipv6_address(product_client, product, monkeypatch):
    from app.modules.db.db_model import ConfigVersion
    address = '2001:0db8:0:1::2'
    Server.update(ip=address).where(Server.server_id == product.server.server_id).execute()
    saved = Path(cfg.generate_config_path('haproxy', address))
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_bytes(b'backend saved\n')
    remote = '/etc/haproxy/haproxy.cfg'
    ConfigVersion.create(server_id=product.server.server_id, user_id=product.admin.user_id,
                         service='haproxy', local_path=str(saved.resolve()), remote_path=remote,
                         diff='', date='2026-10-05 10:00:00')
    calls = []
    monkeypatch.setattr(config_mod, 'master_slave_upload_and_restart',
                        lambda *args, **kwargs: calls.append((args, kwargs)) or 'valid')
    response = product_client.post('/config/haproxy/show', json={'serv': address, 'configver': saved.name})
    assert response.status_code == 200
    response = product_client.post(f'/config/versions/haproxy/{address}/{saved.name}/save', json={'action': 'save'})
    assert response.status_code == 201, response.json
    assert len(calls) == 1
    assert calls[0][0][:2] == (address, str(saved.resolve()))
    assert calls[0][1]['config_file_name'] == remote


def test_saved_version_list_uses_native_path_basename(monkeypatch):
    import ntpath
    from app.modules.roxywi import common as roxywi_common
    address = '2001:db8::1'
    filename = cfg.server_config_prefix(address) + '-saved.cfg'
    with monkeypatch.context() as patch:
        patch.setattr(roxywi_common.glob, 'glob', lambda _: [ntpath.join(r'C:\saved', filename)])
        patch.setattr(roxywi_common.os.path, 'basename', ntpath.basename)
        assert roxywi_common.get_files(r'C:\saved', 'cfg', address) == [filename]


def test_history_without_selected_server_still_opens(product_client):
    response = product_client.get('/config/versions/haproxy')
    assert response.status_code == 200
    assert b'id="serv"' in response.data


@pytest.mark.parametrize('method,path', [
    ('GET', '/config/versions/haproxy/{ip}'),
    ('GET', '/config/versions/haproxy/{ip}/saved.cfg'),
    ('POST', '/config/versions/haproxy/{ip}/saved.cfg/save'),
    ('GET', '/config/section/haproxy/{ip}'),
    ('GET', '/config/section/haproxy/{ip}/global'),
    ('POST', '/config/section/haproxy/{ip}/save'),
])
def test_ipv6_history_and_section_paths_keep_group_access(product_client, product, monkeypatch, method, path):
    from app.modules.db.db_model import UserGroups
    other = '2001:0db8:0:1::2'
    Server.update(ip=other).where(Server.server_id == product.other.server_id).execute()
    UserGroups.update(user_role_id=3).where(UserGroups.user_id == product.admin.user_id).execute()
    def no_transfer(*args, **kwargs):
        pytest.fail('A different group must never reach configuration transfer')
    monkeypatch.setattr(config_mod, 'get_config', no_transfer)
    monkeypatch.setattr(config_mod, 'master_slave_upload_and_restart', no_transfer)
    response = product_client.open(path.format(ip=other), method=method, json={} if method == 'POST' else None)
    assert response.status_code == 403
