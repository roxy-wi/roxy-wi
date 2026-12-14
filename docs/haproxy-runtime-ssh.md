# Native HAProxy Runtime API over SSH

Server administrators can choose **HAProxy → Settings → Runtime API transport**
independently for each server. Existing deployments keep TCP. No schema migration
is required. Container deployments keep their existing namespace transport.

1. Install socat and verify the host key and server SSH credential. Configure two
   different Unix sockets in HAProxy's global section. For example, with an
   existing restricted monitoring account named `monitor` and an admin socket
   accessed via noninteractive sudo, use the following configuration.

   ```haproxy
   stats socket /run/haproxy/stats-read.sock user monitor mode 600 level user
   stats socket /run/haproxy/admin.sock mode 600 level admin
   ```

2. Preserve any existing listener handoff options. Validate and reload HAProxy.
   Select **SSH**, enter the actual paths and choose the monitoring credential.
   Allowed paths are /run/haproxy.sock and /run/haproxy/*.sock or their /var/run
   equivalents. Use directories and socket paths protected against replacement.
3. Overview and Stats use the monitoring account without sudo for the exact
   commands `show info` and `show stat`. Leaving the credential blank reuses
   the server login without sudo and does not isolate the SSH identities.
   Use a dedicated key restricted to the read socket when isolation is needed.
   The interactive console, session and table operations, server actions and
   limit changes use the server credential and admin socket. The remote
   certificate and managed ACL helpers use that socket locally.
4. Verify the dashboard and an authorized reversible action on a test backend.
   Inventory other consumers before removing any TCP listener. Separate Checker
   and Metrics workers still require their own connectivity. The setting does
   not edit haproxy.cfg, the HTTP stats listener or firewall rules.
5. On an SSH error, inspect the actual state before repeating an action.
   There is no automatic TCP fallback or replay. To revert, restore the previous
   endpoint first and explicitly switch the server setting back to TCP.
