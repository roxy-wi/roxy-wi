"""Offline preflight for a detached SQLite Roxy-WI controller restore.

This intentionally does not import the application, run migrations, start a
queue consumer, connect to a remote host, or read the live controller config.
"""

import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import stat

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization


# Mirrors the controller credential rotation and authentication storage formats.
# Keep this explicit: database column names are trusted constants, never input.
RAW_SECRETS = {
    'cred': ('password', 'passphrase', 'private_key'),
    'oidc_providers': ('client_secret_encrypted',),
    'pacemaker_changes': ('candidate', 'previous', 'result', 'details'),
    'authentication_challenges': ('payload',),
    'totp_credentials': ('secret_encrypted',),
}
PREFIXED_SECRETS = {
    'installation_tasks': ('operation_payload',),
    'audit_destination_revisions': ('credentials_encrypted',),
    'lets_encrypt_state': ('credentials', 'pending_config'),
    'lets_encrypt_dns_profiles': ('credentials',),
    'certificate_sources': ('configuration',),
    'operational_assessments': ('result',),
    'ha_maintenance_plans': ('payload',),
    'managed_acl_feeds': ('configuration',),
    'managed_acl_versions': ('content', 'details'),
    'connection_profiles': ('credentials_encrypted',),
    'connection_profile_revisions': ('credentials_encrypted',),
}
MANDATORY_SECRETS = {
    ('audit_destination_revisions', 'credentials_encrypted'),
    ('connection_profiles', 'credentials_encrypted'),
    ('connection_profile_revisions', 'credentials_encrypted'),
    ('authentication_challenges', 'payload'), ('totp_credentials', 'secret_encrypted'),
    ('certificate_sources', 'configuration'), ('lets_encrypt_dns_profiles', 'credentials'),
    ('ha_maintenance_plans', 'payload'), ('managed_acl_feeds', 'configuration'),
    ('managed_acl_versions', 'content'),
}
REQUIRED_COLUMNS = {
    'user': ('id', 'password'), 'servers': ('id', 'registration_key'),
    'settings': ('param', 'value'), 'groups': ('id',),
    'migrations': ('name',), 'config_versions': ('local_path',),
    'installation_tasks': ('operation_id', 'status', 'operation_payload'),
    'audit_deliveries': ('status',),
    'lets_encrypt_state': ('le_id', 'applied_revision', 'status', 'fingerprint', 'credentials', 'pending_config'),
}
OPERATION_STATES = ('created', 'published', 'running', 'completed', 'failed')
AUDIT_STATES = ('pending', 'sending', 'failed', 'transport_handoff', 'receiver_accepted', 'datagram_sent')
MIGRATIONS = Path(__file__).parent / 'app/modules/db/migrations'


def issue(report, severity, code, **counts):
    report[severity].append({'code': code, **counts})


def inside_file(root, path):
    """Never follow a persisted pointer outside the detached restore."""
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError('File outside restore or not a regular file')
    return resolved


def fingerprint(path):
    details = path.stat()
    return details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns


def has_sidecars(path):
    return any(os.path.lexists(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal'))


def schema_check(connection, report):
    required = {table: set(columns) for table, columns in REQUIRED_COLUMNS.items()}
    for mapping in (RAW_SECRETS, PREFIXED_SECRETS):
        for table, columns in mapping.items():
            required.setdefault(table, set()).update(columns)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = 0
    for table, columns in required.items():
        if table not in tables:
            missing += 1
            issue(report, 'errors', 'missing_table', table=table)
        else:
            actual = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
            if not columns <= actual:
                missing += 1
                issue(report, 'errors', 'missing_columns', table=table, count=len(columns - actual))
    if missing:
        return False
    expected = {path.stem for path in MIGRATIONS.glob('*.py') if not path.name.startswith('__')}
    if not expected:
        issue(report, 'errors', 'migration_sources_unavailable')
        return False
    applied = {row[0] for row in connection.execute('SELECT name FROM migrations')}
    pending, unknown = len(expected - applied), len(applied - expected)
    users = connection.execute('SELECT COUNT(*) FROM user').fetchone()[0]
    report['checks']['users'] = users
    if not users:
        issue(report, 'errors', 'no_users_in_snapshot')
    report['checks']['migrations'] = {'expected': len(expected), 'applied': len(applied),
                                      'pending': pending, 'unknown': unknown}
    if pending or unknown:
        issue(report, 'errors', 'migration_mismatch', pending=pending, unknown=unknown)
    return True


def secret_check(connection, fernet, report):
    decrypted, invalid, legacy = 0, 0, 0
    for prefixed, mapping in ((False, RAW_SECRETS), (True, PREFIXED_SECRETS)):
        for table, fields in mapping.items():
            for field in fields:
                field_invalid = 0
                selection = f'SELECT "{field}" FROM "{table}"'
                if table == 'installation_tasks':
                    # Legacy installation history has no operation ID or payload.
                    selection += ' WHERE operation_id IS NOT NULL OR operation_payload IS NOT NULL'
                for (value,) in connection.execute(selection):
                    if value in (None, '', b'') or (table in ('cred', 'oidc_providers') and value == 'None'):
                        if (table, field) in MANDATORY_SECRETS or table == 'installation_tasks':
                            field_invalid += 1
                        continue
                    try:
                        token = value.encode('ascii') if isinstance(value, str) else value
                        if prefixed:
                            if not isinstance(token, bytes) or not token.startswith(b'fernet:'):
                                # Only the existing early operation-payload compatibility
                                # path accepts raw JSON, never other secret fields.
                                if table == 'installation_tasks' and isinstance(json.loads(token), dict):
                                    legacy += 1
                                    continue
                                raise ValueError('Missing encryption prefix')
                            token = token[len(b'fernet:'):]
                        plaintext = fernet.decrypt(token)
                        # Stored operation payloads must decode as objects as well as
                        # decrypt: otherwise a recovered worker cannot consume them.
                        if table == 'installation_tasks' and not isinstance(json.loads(plaintext), dict):
                            raise ValueError('Operation payload is not an object')
                        decrypted += 1
                    except (InvalidToken, ValueError, UnicodeError, TypeError, RecursionError):
                        field_invalid += 1
                if field_invalid:
                    invalid += field_invalid
                    issue(report, 'errors', 'invalid_encrypted_state', table=table, field=field, count=field_invalid)
    report['checks']['encrypted_state'] = {'decrypted': decrypted, 'invalid': invalid, 'legacy_payloads': legacy}
    if not decrypted and not invalid:
        issue(report, 'warnings', 'key_not_verified_no_encrypted_records')
    if legacy:
        issue(report, 'warnings', 'legacy_unencrypted_operations', count=legacy)


def file_check(connection, root, original, report):
    versions, missing, outside = 0, 0, 0
    for (stored,) in connection.execute('SELECT local_path FROM config_versions'):
        versions += 1
        try:
            original_path = PurePosixPath(stored)
            if not original_path.is_absolute() or '..' in original_path.parts:
                raise ValueError('Unsafe file pointer')
            relative = original_path.relative_to(original)
            path = inside_file(root, root / relative)
            with path.open('rb') as stream:
                stream.read(1)  # Test readability, not content equivalence.
        except (FileNotFoundError, PermissionError, OSError):
            missing += 1
        except (ValueError, TypeError):
            outside += 1
    report['checks']['configuration_versions'] = {'referenced': versions, 'unreadable': missing, 'outside_restore': outside}
    if missing or outside:
        issue(report, 'errors', 'configuration_versions_unavailable', missing=missing, outside_restore=outside)

    checked, invalid = 0, 0
    for le_id, revision, stored_fingerprint in connection.execute(
            "SELECT le_id, applied_revision, fingerprint FROM lets_encrypt_state WHERE applied_revision>0 AND status!='deleted'"):
        checked += 1
        try:
            if type(le_id) is not int or type(revision) is not int or le_id < 1:
                raise ValueError('Invalid certificate identifier')
            path = inside_file(root, root / 'letsencrypt' / str(le_id) / f'r{revision}' / 'bundle.json')
            # Bound memory on malformed snapshots; a normal PEM chain is much smaller.
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError('Oversized certificate bundle')
            bundle = json.loads(path.read_bytes())
            certificate = x509.load_pem_x509_certificates(bundle['fullchain'].encode('ascii'))[0]
            key = serialization.load_pem_private_key(bundle['key'].encode('ascii'), password=None)
            def public(value):
                return value.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            if public(certificate.public_key()) != public(key.public_key()):
                raise ValueError('Mismatched certificate key')
            if stored_fingerprint and certificate.fingerprint(hashes.SHA256()).hex() != stored_fingerprint:
                raise ValueError('Mismatched certificate fingerprint')
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, UnicodeError,
                UnsupportedAlgorithm, RecursionError, RuntimeError):
            invalid += 1
    report['checks']['issued_certificate_bundles'] = {'referenced': checked, 'invalid_or_unreadable': invalid}
    if invalid:
        issue(report, 'errors', 'issued_certificate_bundles_unavailable', count=invalid)


def status_counts(connection, query, allowed):
    result = Counter({status: 0 for status in (*allowed, 'other')})
    for status, count in connection.execute(query):
        result[status if status in allowed else 'other'] += count
    return dict(result)


def queue_check(connection, report):
    ops = status_counts(connection, 'SELECT status, COUNT(*) FROM installation_tasks '
                        'WHERE operation_id IS NOT NULL GROUP BY status', OPERATION_STATES)
    audit = status_counts(connection, 'SELECT status, COUNT(*) FROM audit_deliveries GROUP BY status', AUDIT_STATES)
    report['checks']['operations'] = ops
    report['checks']['audit_deliveries'] = audit
    unfinished = sum(ops[s] for s in ('created', 'published', 'running', 'other'))
    outstanding = sum(audit[s] for s in ('pending', 'sending', 'failed', 'other'))
    if unfinished:
        issue(report, 'warnings', 'operations_require_reconciliation', count=unfinished)
    if outstanding:
        issue(report, 'warnings', 'audit_deliveries_require_reconciliation', count=outstanding)


def verify(state_dir, database_name, original_state_dir, secret_phrase):
    report = {'format': 1, 'status': 'blocked', 'checks': {}, 'errors': [], 'warnings': []}
    try:
        fernet = Fernet(secret_phrase.strip().encode('ascii'))
    except (AttributeError, ValueError, UnicodeError):
        issue(report, 'errors', 'invalid_credential_key')
        return report
    try:
        root = Path(state_dir).resolve(strict=True)
        original = PurePosixPath(original_state_dir)
        if (not root.is_dir() or not original.is_absolute() or '..' in original.parts
                or original == PurePosixPath('/') or str(root) == str(original)):
            raise ValueError('Invalid restore roots')
        requested = root / database_name
        database_path = inside_file(root, requested)
        # Immutable mode avoids SQLite creating WAL/shm files in the backup.
        # Reject sidecars rather than silently ignoring uncheckpointed pages.
        if has_sidecars(requested) or has_sidecars(database_path):
            issue(report, 'errors', 'sqlite_sidecars_present')
            return report
        before = fingerprint(database_path)
        with closing(sqlite3.connect(database_path.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
            connection.execute('PRAGMA trusted_schema=OFF')
            connection.execute('PRAGMA query_only=ON')
            if [r[0] for r in connection.execute('PRAGMA integrity_check')] != ['ok']:
                issue(report, 'errors', 'sqlite_integrity_failed')
            else:
                report['checks']['sqlite_integrity'] = 'ok'
                violations = sum(1 for _ in connection.execute('PRAGMA foreign_key_check'))
                report['checks']['foreign_key_violations'] = violations
                if violations:
                    issue(report, 'errors', 'sqlite_foreign_key_violations', count=violations)
                if schema_check(connection, report):
                    secret_check(connection, fernet, report)
                    file_check(connection, root, original, report)
                    queue_check(connection, report)
        if before != fingerprint(database_path) or has_sidecars(requested) or has_sidecars(database_path):
            issue(report, 'errors', 'sqlite_snapshot_changed')
    except sqlite3.Error:
        issue(report, 'errors', 'sqlite_unreadable_or_invalid')
    except (OSError, ValueError, RuntimeError):
        issue(report, 'errors', 'restore_path_unavailable')
    report['status'] = 'blocked' if report['errors'] else 'review_required' if report['warnings'] else 'passed'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', required=True, help='Detached restore directory, never the active controller')
    parser.add_argument('--database', default='roxy-wi.db', help='SQLite backup file inside the restore directory')
    parser.add_argument('--original-state-dir', default='/var/lib/roxy-wi', help='Original controller library path')
    args = parser.parse_args()
    report = verify(args.state_dir, args.database, args.original_state_dir, os.environ.get('ROXYWI_SECRET_PHRASE', ''))
    print(json.dumps(report, sort_keys=True, indent=2))
    return {'passed': 0, 'blocked': 2, 'review_required': 3}[report['status']]


if __name__ == '__main__':
    raise SystemExit(main())
