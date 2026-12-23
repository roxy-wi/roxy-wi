# HA service readiness

In HAProxy → Service map, discover the proxy configuration and select **HA service readiness** from a publication associated with a registered Keepalived or Pacemaker cluster. Choose one registered cluster, one discovered listener and one candidate backend pool. The check is an asynchronous, read-only assessment of the registered members (up to 16). Older discovery snapshots must be refreshed before the action is available.

Each member is checked using its existing HAProxy Runtime API Stats connection (TCP or SSH). The report distinguishes:

- **observed**: the named frontend is open, a runtime listener row matches the selected address, and the selected backend pool has a positively weighted UP member with successful health-check evidence;
- **unavailable**: the selected frontend, listener or pool reports unavailable;
- **unknown**: one or more observations cannot be established, including missing per-socket stats, unavailable Runtime API, missing or ambiguous configuration mapping, or absence of positively checked members;
- **stale**: the discovery or configuration fingerprint changed during the assessment. Rediscover before interpreting results. Anchor drift stops the remaining checks.

HAProxy configurations without per-socket statistics or without runtime listener addresses cannot establish the exact listener's state from an OPEN frontend alone. Address-family options can also make the evidence insufficient. The report describes runtime observations, not active network probes. It does not establish VIP ownership, health-check freshness beyond the runtime data, loaded routing expressions, successful client requests, or failover eligibility. Conditional routing and multiple backend pools are not adjudicated; each selected candidate is examined separately.

The queue and reports bind group, permissions, source discovery and registered member identity (including Stats transport) to the selection; a superseded discovery or changed registration invalidates report access. No HA resource, VIP, proxy configuration, runtime setting, or failover controller is changed. Reports are scoped to authorized operators and stored encrypted in the existing assessment store.
