# Resolve audit deliveries from the approved shared profile revision

This integrates [external audit #457](https://github.com/roxy-wi/roxy-wi/pull/457) with [connection profiles #456](https://github.com/roxy-wi/roxy-wi/pull/456). The comparison base combines the two unmerged proposals and keeps the separate inline mode.

Choose a profile and revision for HTTPS or syslog. The outbox resolves the exact approved revision, checks group visibility and enabled state, and keeps no second copy of shared secrets. Global receivers require a shared profile and reserve the reference under the system group with a distinct consumer key. Pruning and deletion release only their own references inside the audit transaction.

[Audit guide](../external-audit.md)
