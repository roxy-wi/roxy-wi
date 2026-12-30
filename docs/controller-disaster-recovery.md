# Roxy-WI controller disaster recovery

The web, scheduler, service-events and Operations roles share controller data and the RabbitMQ broker. Redundant web replicas alone do not provide controller HA. The Helm chart supports external MariaDB for HA deployments; SQLite is for a single controller. Broker quorum queues, replicated storage, backups, routing and failover require separate operator design. The [Podman controller guide](podman-controller.md) covers single-controller startup and upgrade.

## Capture a consistent recovery point

Keep encrypted off-host backups of the entire application state directory (normally `/var/lib/roxy-wi`), the configured database, deployment configuration and exact image/release, and the original secret material, including the credential encryption key (`ROXYWI_SECRET_PHRASE` or `[main] secret_phrase` in existing deployments). The application also needs its signing secret configuration, original public URL/passkey relying-party settings, and deployment-specific secret references. Where RabbitMQ data is part of the backup, use its supported backup/restore procedure and preserve broker configuration, node identity and credentials. Do not copy a running MariaDB data directory. Backups contain private keys, credentials and configuration: restrict access, encrypt at rest and test recovery separately from production.

For an offline consistency point, stop or drain **all** controller writers (web, scheduler, Operations and service-events). Ensure there is no second controller writing to the same database or sending commands. Preserve the application state files and a standalone SQLite backup via the SQLite backup API. Do not copy only the main file of a WAL database. The source must remain quiescent throughout the database and application file capture. For example, on a stopped SQLite controller, create a private staging directory and place a copy of the state files there **excluding the SQLite database and its sidecars**, then create the database snapshot with an offline tool that has SQLite support:

```sh
umask 077
python3 - /var/lib/roxy-wi/roxy-wi.db /secure/backup/roxy-wi.db <<'PY'
import sqlite3, sys
from pathlib import Path
source = Path(sys.argv[1]).resolve(strict=True)
target = Path(sys.argv[2])
if target.exists():
    raise SystemExit('Choose a new backup file; do not overwrite an existing one')
with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as db:
    with sqlite3.connect(target) as snapshot:
        db.backup(snapshot)
        snapshot.execute('PRAGMA journal_mode=DELETE')
PY
```

Substitute actual source and staging paths. The original controller DB contents are not modified by the backup API; the new file is a detached checkpointed snapshot. Do not include live SQLite `-wal`, `-shm` or `-journal` sidecars with this checkpointed backup. Record a manifest (e.g. checksums over the entire backup) and protect it with the same backup controls. File presence cannot establish that an application directory and database are from the same time: a consistent capture and independent manifest remain necessary.

## Preflight a detached SQLite restore

Restore the backup to a private, separate directory or temporary volume that is **not the original controller path**. Do not start the application. Use the `verify_controller_restore.py` command from the same release/image as the database snapshot. Pass the original Fernet key securely through the environment, not as a command-line argument or literal shell history. For example, using Bash:

```sh
read -r -s -p 'Original credential encryption key: ' ROXYWI_SECRET_PHRASE
printf '\n'
export ROXYWI_SECRET_PHRASE
python3 verify_controller_restore.py --state-dir /secure/restored-copy
unset ROXYWI_SECRET_PHRASE
```

The default database filename inside the restored directory is `roxy-wi.db`. Override with `--database` for a different file **inside** that directory. For native installations with a different library path, pass the recorded absolute original path through `--original-state-dir`. The verifier remaps stored configuration file pointers to the detached restore, never reads the original source directory, and refuses symlinks out of the restore. If configuration versions were stored outside the original library directory, this preflight reports them as unresolved: preserve the separately configured directory and review those files separately, or restore a supported layout using your normal migration process. It will not silently rewrite paths.

In Compose/Podman/Helm, run the same Python entry point using the matching application image and a detached snapshot mounted **read-only**, without network access (for example `--network none` with Docker). Do not use the running controller container or the active database PVC. The verifier is intentionally not an automatic migration or startup command and never starts a broker or worker.

The JSON report checks SQLite integrity, foreign keys, selected schema/recorded migration compatibility, presence of users, authentication of the explicitly supported stored Fernet fields (credentials, OIDC, TOTP/authentication challenges, connection profiles, certificate state, audit receiver revisions, operations and assessment state), readable referenced configuration versions, and private-key/certificate matching for issued local Let's Encrypt bundles. It counts incomplete Operations and audit deliveries without printing their payloads, identity data, paths or secret values. Status and exit codes:

- `passed` (0): the checks passed for the detached files; this is **not** a production startup authorization.
- `blocked` (2): a required check failed. Recover the correct backup/key, repair the missing backup content or use the matching application release, then repeat. No migrations or changes were made.
- `review_required` (3): no blocking integrity failure was detected, but encrypted state may be absent, legacy unencrypted operations exist or unfinished work needs reconciliation. Review before startup.

The verifier does not test MariaDB dumps, JWT/signing keys, every private file, external certificate/proxy endpoints, actual authentication, broker queues, external database credentials, storage checksums, or live failover. A valid-format Fernet key without any encrypted records cannot prove it is correct. Expiry/trust/hostname and live certificate serving are separate checks. Restore a MariaDB dump on a disposable MariaDB instance and exercise the real application instead; this CLI is deliberately SQLite-only. Upgrade from an older release only after verifying the backup using its matching image. A missing/mismatched migration is not permission to migrate the only backup.

## Reconcile operations before starting the recovered controller

A snapshot can be older than side effects that have already happened on managed servers. A `published` operation may have lost its RabbitMQ message; `running` may have partially applied or finished outside Roxy-WI. The existing worker claims operations using database state and lease recovery, which is not an exactly-once guarantee for work on remote systems. Audit handoffs may also have succeeded outside the restored snapshot. Even a clean report cannot establish that no later work occurred.

Keep the original controller fenced, and the recovered scheduler, service-events and Operations roles stopped. Compare unfinished task history with the backed-up broker and the actual managed-server state, including in-progress changes, backup jobs, external audit and certificate deployments. Do not reset task statuses, blindly republish from the restored database or start a fresh broker against unresolved tasks. If broker data was lost, explicitly reconcile with the operator; no automated replay is part of this procedure. Resolve uncertain side effects using the corresponding service workflow, preserving audit and recovery evidence. Keep independent backup copies untouched.

Only after reconciliation, validate a disposable deployment with the original keys, configuration and compatible image, preferably with outbound access blocked or synthetic targets. Verify web login, credential access, configuration version restore, local certificates, broker health, all role readiness and the corresponding safe test workflow. The repository's `tests/container_restore_smoke.py` exercises synthetic SQLite/MariaDB cold restore with original volumes removed and a preserved durable message, including the SQLite offline preflight. It is not a real multi-node controller failover test. Record measured recovery-point and recovery-time objectives and rehearse before relying on them.
