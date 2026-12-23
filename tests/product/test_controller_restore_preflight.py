"""Exercise the offline CLI against actual migrated disposable controller snapshots."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes

from app.modules.db.db_model import ConfigVersion, Cred, InstallationTasks, LetsEncryptState, TotpCredential
from app.modules.operations.queue import serialize_operation_payload
from app.modules.server.ssh import crypt_password, _get_fernet_key
from tests.fixtures.certificate_runtime import make_pem


SCRIPT = Path(__file__).resolve().parents[2] / 'verify_controller_restore.py'


@pytest.fixture
def restored_controller(product):
    root = product.root / 'lib'
    root.mkdir(exist_ok=True)
    config = root / 'configs/hap_config/config.cfg'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('# synthetic configuration\n')
    ConfigVersion.create(server_id=product.server.server_id, user_id=product.admin.user_id,
                         service='haproxy', local_path=str(config), remote_path='/etc/haproxy/haproxy.cfg', diff='+ fixture')
    pem = make_pem(42)
    certificate, marker, private = pem.partition('-----BEGIN PRIVATE KEY-----')
    bundle = root / 'letsencrypt/42/r1/bundle.json'
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_text(json.dumps({'fullchain': certificate, 'key': marker + private}))
    LetsEncryptState.create(le_id=42, applied_revision=1, pem_name='example.test.pem', status='active',
                            fingerprint=x509.load_pem_x509_certificate(certificate.encode()).fingerprint(hashes.SHA256()).hex(),
                            credentials=serialize_operation_payload({'api_token': 'SyntheticDnsToken-WillNeverBePrinted'}))
    TotpCredential.create(user_id=product.admin.user_id, secret_encrypted=crypt_password('SyntheticTotpSecret'), created_at=1)
    InstallationTasks.create(service_name='Synthetic operation', status='completed', group_id=1,
                             user_id=product.admin.user_id, operation_id='completed-fixture', operation_type='proxy-assessment',
                             operation_payload=serialize_operation_payload({'password': 'SyntheticOperationSecret'}))
    # Use SQLite's backup API, not a byte copy of the active WAL database.
    backup = product.root / 'backup'
    shutil.copytree(root, backup)
    with sqlite3.connect(backup / 'roxy-wi.db') as destination:
        product.db.connection().backup(destination)
        destination.execute('PRAGMA journal_mode=DELETE')
    destination.close()
    restored = product.root / 'restored'
    shutil.copytree(backup, restored)
    # The detached restore must not accidentally fall back to the original files.
    shutil.rmtree(root)
    return restored, backup, root, _get_fernet_key()


def digest_tree(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file() and not path.is_symlink()}


def run(snapshot, original, key):
    before = digest_tree(snapshot)
    result = subprocess.run([sys.executable, str(SCRIPT), '--state-dir', str(snapshot),
                             '--original-state-dir', str(original)], env={**os.environ, 'ROXYWI_SECRET_PHRASE': key},
                            text=True, capture_output=True, timeout=30)
    assert digest_tree(snapshot) == before
    assert not result.stderr, result.stderr
    for secret in ('SyntheticDnsToken', 'SyntheticSSHPassword', 'SyntheticTotpSecret', 'SyntheticOperationSecret', key):
        if secret:
            assert secret not in result.stdout
    return result.returncode, json.loads(result.stdout)


def mutate(snapshot, query, values=()):
    with sqlite3.connect(snapshot / 'roxy-wi.db') as connection:
        connection.execute(query, values)
    connection.close()


def test_detached_backup_verification_and_wrong_key_recovery(restored_controller):
    restored, _backup, original, key = restored_controller
    result, report = run(restored, original, key)
    assert result == 0, report
    assert report['status'] == 'passed'
    assert report['checks']['encrypted_state']['decrypted'] >= 4
    assert report['checks']['configuration_versions'] == {'referenced': 1, 'unreadable': 0, 'outside_restore': 0}
    assert report['checks']['issued_certificate_bundles']['referenced'] == 1
    result, report = run(restored, original, Fernet.generate_key().decode())
    assert result == 2 and report['checks']['encrypted_state']['invalid'] >= 4
    assert run(restored, original, key)[0] == 0


@pytest.mark.parametrize('fault,code', [
    ('missing_config', 'configuration_versions_unavailable'),
    ('wrong_certificate_key', 'issued_certificate_bundles_unavailable'),
    ('bad_encryption', 'invalid_encrypted_state'),
    ('missing_operation_payload', 'invalid_encrypted_state'),
    ('missing_totp_secret', 'invalid_encrypted_state'),
    ('foreign_key_violation', 'sqlite_foreign_key_violations'),
    ('missing_migration', 'migration_mismatch'),
    ('unknown_migration', 'migration_mismatch'),
    ('missing_table', 'missing_table'),
    ('truncated_db', 'sqlite_unreadable_or_invalid'),
    ('wal_sidecar', 'sqlite_sidecars_present'),
    ('external_path', 'configuration_versions_unavailable'),
    ('escaped_symlink', 'configuration_versions_unavailable'),
])
def test_failed_restore_is_blocked_then_fresh_backup_succeeds(restored_controller, fault, code):
    restored, backup, original, key = restored_controller
    cfg = restored / 'configs/hap_config/config.cfg'
    if fault == 'missing_config':
        cfg.unlink()
    elif fault == 'wrong_certificate_key':
        path = restored / 'letsencrypt/42/r1/bundle.json'
        value = json.loads(path.read_text())
        value['key'] = '-----BEGIN PRIVATE KEY-----' + make_pem(77).partition('-----BEGIN PRIVATE KEY-----')[2]
        path.write_text(json.dumps(value))
    elif fault == 'bad_encryption':
        mutate(restored, 'UPDATE cred SET password=? WHERE id=11', ('bad-token',))
    elif fault == 'missing_operation_payload':
        mutate(restored, 'UPDATE installation_tasks SET operation_payload=NULL WHERE operation_id=?', ('completed-fixture',))
    elif fault == 'missing_totp_secret':
        mutate(restored, 'UPDATE totp_credentials SET secret_encrypted=?', ('',))
    elif fault == 'foreign_key_violation':
        mutate(restored, 'INSERT INTO totp_credentials(user_id,secret_encrypted,last_counter,created_at) '
                         'SELECT 99999,secret_encrypted,last_counter,created_at FROM totp_credentials LIMIT 1')
    elif fault == 'missing_migration':
        mutate(restored, 'DELETE FROM migrations WHERE id=(SELECT MAX(id) FROM migrations)')
    elif fault == 'unknown_migration':
        mutate(restored, 'INSERT INTO migrations(name,applied_at) VALUES (?,?)', ('future_migration', '2026-01-01'))
    elif fault == 'missing_table':
        mutate(restored, 'DROP TABLE totp_credentials')
    elif fault == 'truncated_db':
        (restored / 'roxy-wi.db').write_bytes(b'Not a SQLite database')
    elif fault == 'wal_sidecar':
        (restored / 'roxy-wi.db-wal').write_bytes(b'Uncheckpointed WAL')
    elif fault == 'external_path':
        mutate(restored, 'UPDATE config_versions SET local_path=?', ('/unrelated/private/host.conf',))
    elif fault == 'escaped_symlink':
        cfg.unlink()
        cfg.symlink_to(backup / 'configs/hap_config/config.cfg')
    result, report = run(restored, original, key)
    assert result == 2, report
    assert code in {item['code'] for item in report['errors']}, report
    shutil.rmtree(restored)
    shutil.copytree(backup, restored)
    assert run(restored, original, key)[0] == 0


def test_published_running_and_audit_backlog_are_not_replayed(restored_controller):
    restored, _backup, original, key = restored_controller
    for state in ('published', 'running', 'created'):
        mutate(restored, '''INSERT INTO installation_tasks(service_name,status,operation_id,operation_type,operation_payload,
               start_date,finish_date,updated_at,attempts) SELECT service_name,?,?,operation_type,operation_payload,
               start_date,finish_date,updated_at,attempts FROM installation_tasks WHERE operation_id='completed-fixture' ''',
               (state, state + '-fixture'))
    mutate(restored, '''INSERT INTO audit_deliveries(event_id,destination_revision_id,status,attempts,retry_at)
                        VALUES('fixture-event',42,'sending',1, '2026-01-01')''')
    result, report = run(restored, original, key)
    assert result == 3, report
    assert report['status'] == 'review_required'
    assert report['checks']['operations']['published'] == report['checks']['operations']['running'] == 1
    assert report['checks']['audit_deliveries']['sending'] == 1
    assert {item['code'] for item in report['warnings']} == {'operations_require_reconciliation', 'audit_deliveries_require_reconciliation'}


def test_missing_or_invalid_key_refuses_snapshot(restored_controller):
    restored, _backup, original, _key = restored_controller
    result, report = run(restored, original, '')
    assert result == 2 and report['errors'][0]['code'] == 'invalid_credential_key'



def test_valid_format_key_cannot_be_proven_without_encrypted_records(restored_controller):
    restored, _backup, original, key = restored_controller
    mutate(restored, 'UPDATE cred SET password=NULL,passphrase=NULL,private_key=NULL')
    mutate(restored, 'DELETE FROM installation_tasks')
    mutate(restored, 'DELETE FROM totp_credentials')
    mutate(restored, 'DELETE FROM lets_encrypt_state')
    result, report = run(restored, original, key)
    assert result == 3, report
    assert report['checks']['encrypted_state']['decrypted'] == 0
    assert report['warnings'][0]['code'] == 'key_not_verified_no_encrypted_records'


def test_legacy_operation_payload_is_reported_without_plaintext(restored_controller):
    restored, _backup, original, key = restored_controller
    mutate(restored, 'UPDATE installation_tasks SET operation_payload=? WHERE operation_id=?',
           (json.dumps({'password': 'SyntheticOperationSecret'}), 'completed-fixture'))
    result, report = run(restored, original, key)
    assert result == 3, report
    assert report['checks']['encrypted_state']['legacy_payloads'] == 1
    assert report['warnings'][0]['code'] == 'legacy_unencrypted_operations'


def test_offline_cli_ignores_live_database_configuration(restored_controller, monkeypatch):
    restored, _backup, original, key = restored_controller
    trap = restored.parent / 'must-not-be-created.db'
    monkeypatch.setenv('ROXYWI_DATABASE_ENGINE', 'mysql')
    monkeypatch.setenv('ROXYWI_DB_PATH', str(trap))
    monkeypatch.setenv('ROXYWI_MYSQL_HOST', 'invalid.example.test')
    assert run(restored, original, key)[0] == 0
    assert not trap.exists()
