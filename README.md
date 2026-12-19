<p align="center">
  <img src="app/static/images/logo_menu.png" alt="Roxy-WI" width="210">
</p>

# Manage your proxies and HA clusters. Control every change.

> This documentation applies to **Roxy-WI 9.1 and later**.

**Roxy-WI is a self-hosted web interface for HAProxy, NGINX, Apache, Keepalived
and Corosync/Pacemaker.**
Connect existing servers, review configuration changes, coordinate deployments
and follow service health from one place. Built for operators and teams managing
proxies and HA clusters across multiple servers and environments.

**[Try the live demo](https://demo.roxy-wi.org) · [Get started](#get-started) · [Documentation](https://roxy-wi.org/description) · [Plans & support](https://roxy-wi.org/pricing)**

[![Tests](https://github.com/roxy-wi/roxy-wi/actions/workflows/tests.yml/badge.svg)](https://github.com/roxy-wi/roxy-wi/actions/workflows/tests.yml)
[![Container](https://github.com/roxy-wi/roxy-wi/actions/workflows/container.yml/badge.svg)](https://github.com/roxy-wi/roxy-wi/actions/workflows/container.yml)
[![CodeQL](https://github.com/roxy-wi/roxy-wi/actions/workflows/codeql-analysis.yml/badge.svg)](https://github.com/roxy-wi/roxy-wi/actions/workflows/codeql-analysis.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

[![Roxy-WI Overview: servers, worker health and recent logs](.github/images/overview.jpg)](.github/images/overview.jpg)

*Current demo interface with worker health and recent logs. Click a service status to inspect its diagnostics.*

## What you can do

| Your task | How Roxy-WI helps |
| --- | --- |
| Review changes before touching production | Compare configuration differences, validate candidates, require approval and keep an audit trail with **Change Center**. |
| Coordinate a deployment across HA nodes | Choose canaries and batches, check each target, pause between stages and recover or roll back failed changes. |
| Choose and operate your HA technology | Use Keepalived/VRRP or [Corosync/Pacemaker](#corosync-and-pacemaker) with resource management, quorum witnesses and fencing. |
| Review HA readiness | [Audit Keepalived and Pacemaker](docs/ha-readiness.md) with per-node quorum/witness evidence, fencing configuration, declared failure domains and separately labelled test records. |
| Hand a node over for maintenance | [Check quorum and placement, obtain approval, verify drain and return](docs/ha-maintenance.md) from **HA clusters → Actions → Node maintenance**. |
| Configure advanced Pacemaker resources | Use the [graphical configuration wizard](docs/pacemaker-guided-editor.md) for fencing levels, rules, groups/clones, operations and Docker/Podman bundles, then review native validation and simulation. |
| Bring existing infrastructure into one interface | Connect servers over SSH; manage HAProxy, NGINX, Apache and Keepalived configurations and service actions. |
| Adopt an existing Linux HA cluster | Discover Corosync/Pacemaker nodes, verify their identities and configuration, and register the cluster while preserving its running configuration. |
| Choose a managed component runtime | Install HAProxy, NGINX, Apache or a standalone quorum witness with Native/Docker/Podman choices, or [adopt existing containers](docs/managed-containers.md) with an explicit engine and owner. Podman Debian/EL VM qualification is pending. |
| Give the right people access | Organize servers into groups, assign roles and service permissions, and integrate OIDC or LDAP authentication. |
| Keep service health visible | Inspect backends and logs; add monitoring, traffic metrics and notifications as your needs grow. |
| Diagnose a published request | [Inspect DNS, VIP/listener, TCP, TLS/SNI and candidate backends](docs/proxy-diagnostics.md) with bounded, configuration-derived probes and saved evidence. |
| Map published services | [Link domains, listeners, proxies and backend candidates](docs/published-services.md), distinguish discovered and confirmed relationships, and inspect potential node impact. |
| Manage ACL feeds | [Review approved IP/CIDR sources and versions](docs/managed-acl-feeds.md), approve deployment in Change Center, inspect freshness and recover or roll back from the web interface. |
| Manage certificates and configuration history | Issue Let's Encrypt certificates or synchronize CertWarden certificates through [provider connectors](docs/certificate-sources.md), including Pacemaker member targets; verify the [certificate served after deployment](docs/certificate-deployment-verification.md), retain configuration versions and configure backup destinations. |

Some capabilities require a subscription. Change Center requires **Premium**;
see [feature availability](https://roxy-wi.org/pricing) before planning an evaluation.

<details>
<summary>See the HAProxy configuration workspace</summary>

[![Roxy-WI HAProxy configuration workspace: expandable sections, search and editing controls](.github/images/haproxy-config.jpg)](.github/images/haproxy-config.jpg)

*Search configuration sections, switch to source view and edit through a form or text editor, depending on how the section was created.*

</details>

## See a change through to deployment

Change Center keeps the candidate, review decision and target results together.
Creating a draft does not replace the running configuration.

```mermaid
flowchart LR
    A[Create a draft] --> B[Review the diff]
    B --> C[Validate targets]
    C --> D[Approve if required]
    D --> E[Deploy in stages]
    E --> F[Inspect results and drift]
    E --> G[Rollback on failure]
```

Read the [Change Center guide](https://roxy-wi.org/description/change-center) for
canary rollouts, manual promotion, per-node results and recovery.

For a browser-only look, open the [live demo](https://demo.roxy-wi.org) with
`admin` / `admin`. It is a shared demonstration environment that resets hourly.
Use demonstration data only.

## Get started

**Install Linux packages:** see [deployment platforms and installation](https://roxy-wi.org/installation).

**Try Roxy-WI locally:** use the Compose quick start below.
It builds this checkout, starts the application and background workers, and exposes
the interface only at `https://localhost:8443`.

Requirements: Git, Python 3.10+, Docker with Linux containers, and Docker Compose 2.24.4+.

```sh
git clone https://github.com/roxy-wi/roxy-wi.git
cd roxy-wi
python3 docker/quickstart.py start
python3 docker/quickstart.py password
```

Open **https://localhost:8443**, accept the local evaluation certificate, and sign
in as `admin` with the generated password. Secrets and application data persist
between starts. The first build downloads application dependencies.

Continue with [your first server](https://roxy-wi.org/howto/setup#server),
or read the full [quick-start guide](https://roxy-wi.org/description/operations#quickstart) for status, logs and stopping.

## Deployment choices

| Environment | Entry point |
| --- | --- |
| Linux packages | [Installation](https://roxy-wi.org/installation) and [update guide](https://roxy-wi.org/update-guide) |
| Local evaluation | [Compose quick start](https://roxy-wi.org/description/operations#quickstart) with SQLite and local HTTPS |
| Compose for your infrastructure | [Deployment guide](https://roxy-wi.org/description/operations#compose), including MariaDB, HTTPS and persistent storage |
| Podman on a Linux host | [Native Quadlet controller deployment](docs/podman-controller.md), with system or rootless user units, GPG-encrypted Podman secrets, SQLite and local HTTPS; awaiting Debian/EL VM qualification |
| Kubernetes | [Published Helm chart](https://github.com/roxy-wi/roxy-wi/pkgs/container/roxy-wi-charts), [deployment guide](https://roxy-wi.org/description/operations#kubernetes) and [chart source](helm/roxy-wi) |

In **Administration → Tools**, each optional service's menu provides **Install / update**.
Checker, Metrics, Portscanner and Socket support packages, Docker and Podman on an
existing server or the native Roxy-WI host. Keep Alive supports a local package only.
To start, stop or restart a worker, open its actions menu in **Administration → Tools**,
select the server, check the detected runtime and confirm the action. Podman Quadlets
are controlled through their systemd unit, including after their container has stopped.
Installation uses the Operations queue and Ansible; service health continues to use
the existing heartbeat diagnostics. RabbitMQ settings come from Administration and
must be reachable from the selected server.

For local package installation, the native Operations worker needs passwordless sudo
and permission to write package files. A systemd unit using `ProtectSystem=full` needs
`ReadWritePaths=/usr /etc` in its service configuration. Ansible's local temporary
files use the configured private data directory, so `ProtectHome=true` can remain
enabled. Reload systemd and restart Operations after changing its unit.

### Install the Helm chart

The chart is published at `oci://ghcr.io/roxy-wi/roxy-wi-charts`.
Version `10.2.0` uses the `ghcr.io/roxy-wi/roxy-wi:10.2.0` application image
by default. Prepare `roxy-wi-values.yaml` using the
[Helm deployment guide](https://roxy-wi.org/description/operations#kubernetes),
including application secrets, RabbitMQ, persistent storage, database settings
and HTTPS ingress, then install:

```sh
helm upgrade --install roxy-wi oci://ghcr.io/roxy-wi/roxy-wi-charts \
  --version 10.2.0 --namespace roxy-wi --create-namespace \
  --values roxy-wi-values.yaml --wait --wait-for-jobs --timeout 10m
```

RabbitMQ and an optional external MariaDB/MySQL database are provisioned separately.
SQLite is the chart default for one Web replica. For an existing installation,
follow the [Helm update procedure](https://roxy-wi.org/description/operations#helm-updates)
before running an upgrade.

## Documentation

### Corosync and Pacemaker

Choose **Keepalived** or **Corosync / Pacemaker** in **HA Cluster**. Use the
**Services → Corosync / Pacemaker** submenu for cluster status, resources,
configuration, quorum, logs, monitoring and history. **HA cluster → Create Corosync cluster** opens a dialog for creating a new cluster,
adding an existing cluster or preparing a standalone witness.

- Provision supported Linux nodes or adopt a running cluster after reviewing
  discovered membership and configuration.
- Discover installed resource agents, configure resources and fencing devices,
  and define ordering and colocation constraints through web forms.
- Review CIB drafts, validate and simulate changes, apply digest-checked patches,
  and keep encrypted configuration history. Control nodes and resources from the UI.
- Configure an independent TLS quorum witness, installed natively or in Docker,
  and use reviewed membership, witness migration and recovery workflows.
- Install the HA Cluster Exporter, inspect metrics and diagnostics, and manage
  daemon Auto Start policies with safeguards for Pacemaker-owned proxy services.

Corosync provides cluster membership and quorum; Pacemaker coordinates resources
and recovery. Configure and test fencing to isolate an unreachable member before
recovering exclusive resources. Application data replication is configured separately.

Corosync/Pacemaker support was merged in [#440](https://github.com/roxy-wi/roxy-wi/pull/440).
Until it is included in a published release, use a source checkout containing that merge.

See the
[Corosync and Pacemaker guide](docs/corosync-pacemaker.md) for permissions,
Operations requirements and recovery boundaries. The
[HA support matrix](docs/ha-support.md) distinguishes tested platforms, apt/dnf
installation profiles, Docker workflows and SYN-flood settings. All repository
guides are indexed in [docs](docs/README.md).

<details>
<summary>See the Corosync/Pacemaker workspace</summary>

[![Corosync/Pacemaker cluster health, quorum, nodes and resources](docs/screenshots/corosync-pacemaker/overview.png)](docs/screenshots/corosync-pacemaker/overview.png)

*Running lab interface with example addresses and names. See the
[screenshot notes](docs/screenshots/corosync-pacemaker/README.md) and
[verification record](docs/corosync-pacemaker-verification.md) for capture details,
tested Debian/Rocky versions and qualification limits.*

</details>

### HAProxy Stats over SSH

Open the HAProxy service settings for a server. **Stats connection method** defaults to **TCP**.
For a native HAProxy installation, select **SSH**, set **Stats Unix socket path** to the absolute
path on that host and save. Each server can use a different path. The next Stats refresh uses
the saved settings without a Roxy-WI restart.

Install `socat` on the managed host. For example, create a dedicated `haproxy-stats` group, add the
managed SSH account to it and configure this socket in HAProxy's `global` section:

```haproxy
stats socket /run/haproxy/stats-read.sock mode 660 group haproxy-stats level user
```

On Linux the SSH account needs **write permission** on the Unix stream socket to connect and
search permission on the parent directories. HAProxy's `level user` limits the CLI commands.
Roxy-WI reuses the server's SSH credentials and host-key verification. Each snapshot uses one
SSH connection and runs only `show info`, `show stat`, then `show info` without `sudo`.
An SSH or socket failure is reported directly. There is no automatic TCP fallback.

Only the Stats overview uses this setting. Runtime changes and persistent edits that require TCP
still check TCP on all targets before writing. Sessions, stick tables and the Runtime console
keep their existing transports and permissions.

### HAProxy configuration files

Enable **Use multiple configuration files** in the settings of the HAProxy service
on the selected server. It is disabled by default. Roxy-WI reads the ordered
configuration sources from systemd (including environment files and overrides)
or Docker, and compares them with the running HAProxy process when available.
There is no separate argument list to maintain in Roxy-WI.

The settings panel shows detected files and directories. If only the main file
is configured, it explains how to add a directory with `-f` to systemd or the
container command and provides a **Check again** button. Permission, connectivity,
missing-path and unsupported-startup errors are reported separately. Custom
wrapper scripts are not executed or guessed; use an explicit HAProxy command.
The managed host needs Python 3 and permission to inspect startup settings.

Add forms, text editing, saved versions and Change Center retain the selected
file path. Validation uses the detected sources in their original order before
replacing a file. Only non-hidden `.cfg` files directly inside each source
directory participate; subdirectories need their own startup argument. Sources
must remain inside `haproxy_dir` (the configured main file is also allowed).
Docker paths are mapped through existing mounts; saving requires a writable
directory mount because a single-file mount cannot follow atomic replacements.

Configuration links for HAProxy, NGINX, Apache and Keepalived use the same
lossless `_p_` path tokens. The previous slash-to-`92` URL format is no longer
accepted. Open files from the configuration list to obtain new links. Browser
history and drafts keyed by the old format are not migrated.

### Custom Gunicorn configuration

The `web` launcher uses `roxy_wi_gunicorn` by default. To select a custom config,
set `GUNICORN_CMD_ARGS="--config /path/to/gunicorn.conf.py"`. Keep the database
readiness monitor lifecycle by importing its hooks in that config:

```python
from roxy_wi_gunicorn import post_worker_init, worker_exit
```

If you define your own versions of these hooks, call the corresponding Roxy-WI
hook from each one. Application imports belong inside worker hooks, after fork.

| Start here | Operate and integrate |
| --- | --- |
| [Documentation index](https://roxy-wi.org/description) | [Operations](https://roxy-wi.org/description/operations#runtime) and [troubleshooting](https://roxy-wi.org/troubleshooting) |
| [Change Center guide](https://roxy-wi.org/description/change-center) | [Configuration and settings](https://roxy-wi.org/settings) |
| [Plans and feature availability](https://roxy-wi.org/pricing) | [Configuration backups](https://roxy-wi.org/description/backup) |
| [Deployment guide](https://roxy-wi.org/description/operations) | [Let's Encrypt](https://roxy-wi.org/description/letsencrypt) |

### HAProxy IP lists

Manage blacklists and whitelists in **Add → Lists**. Select a server to view the
group catalog, inspect active ACLs, compare files on linked nodes, and edit IPv4,
IPv6 or CIDR entries. **Save and apply** replaces loaded ACLs through Runtime API
transactions (HAProxy 2.4+) and persists the files on each target. New, unused
lists are saved as files; attach them to a configuration section and reload
HAProxy before they can affect traffic. Files also used as maps are managed
separately through Maps.

The editor checks revisions before writing and reports file/runtime results for
each node. A lost response is reported as unknown; use **Reload state** and
review differences before retrying. There is no atomic transaction across nodes.
Deleting a list is blocked while a configuration or active ACL still uses it.
The old list endpoints remain compatible adapters; explicit legacy reload or
restart requests retain their service action. Docker/Podman list files require a
persistent directory mount, not a bind mount of an individual file.

## Community and support

- [Report a bug](https://github.com/roxy-wi/roxy-wi/issues/new/choose) or [discuss an idea](https://github.com/orgs/roxy-wi/discussions).
- [Contribute](CONTRIBUTING.md) code, documentation or a reproducible example.
- [Find support](SUPPORT.md), [compare plans](https://roxy-wi.org/pricing), or follow the [Telegram channel](https://t.me/roxy_wi_channel).
- Report vulnerabilities through the [private reporting instructions](SECURITY.md).

Roxy-WI is licensed under [Apache 2.0](LICENSE). Paid subscriptions provide the
features and support described on the [plans page](https://roxy-wi.org/pricing).
