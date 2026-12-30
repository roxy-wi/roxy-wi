# Documentation in this repository

These guides are versioned with the implementation. Update the relevant guide
and support matrix whenever a workflow, endpoint, deployment requirement or
compatibility boundary changes. Website documentation is maintained separately;
adding a Markdown file here does not publish it to roxy-wi.org.

- [Controller disaster recovery and offline SQLite restore preflight](controller-disaster-recovery.md)
- [Managed IP/CIDR feeds, approval, versions and rollback](managed-acl-feeds.md)
- [Verify the certificate actually served after deployment or renewal](certificate-deployment-verification.md)
- [Published-service map, confirmation and node impact](published-services.md)
- [HAProxy Stats overview over SSH](../README.md#haproxy-stats-over-ssh)
- [SSH fingerprint confirmation and existing-server trust](ssh-host-keys.md)
- [Request-path diagnostics and probe boundaries](proxy-diagnostics.md)
- [Reviewed HA node maintenance and recovery](ha-maintenance.md)
- [Shared Keepalived/Pacemaker readiness and evidence](ha-readiness.md)
- [Personal API tokens](personal-api-tokens.md)
- [Local authenticator MFA, policy, API login and account recovery](local-authentication.md)
- [Local account passkeys, policy and recovery](local-passkeys.md)
- [Managed Docker/Podman components, adoption and witness lifecycle](managed-containers.md)
- [External certificate providers and CertWarden](certificate-sources.md)
- [Roxy-WI controller deployment with Podman Quadlet](podman-controller.md)
- [Guided Pacemaker topology, rules, bundles and operations](pacemaker-guided-editor.md)
- [Verified container versions and deployment inventory](container-update-inventory.md)
- [External audit and syslog export](external-audit.md)
- [HA technologies, platforms, Docker and SYN protection](ha-support.md)
- [Shared connection profiles and outbound authentication](connection-profiles.md)
- [Corosync/Pacemaker administration and HTTP API](corosync-pacemaker.md)
- [Guided witness conversion and recovery](corosync-pacemaker-witness-migration.md)
- [Exporter and daemon Auto Start](corosync-pacemaker-monitoring.md)
- [Planned custom transport migration](corosync-pacemaker-transport-migration.md)
- [GUI/component audit and remaining gaps](corosync-pacemaker-gui-audit.md)
- [Standalone Docker quorum witness](corosync-pacemaker-witness-docker.md)
- [Agent discovery, metadata forms and package management](corosync-pacemaker-agents.md)
- [Control reference, examples and recovery procedures](corosync-pacemaker-controls.md)
- [Reproducing automated and live workflow tests](corosync-pacemaker-testing.md)
- [Verification scope and remaining limits](corosync-pacemaker-verification.md)
- [Project setup and deployment entry points](../README.md#deployment-choices)
