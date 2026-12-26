# Use the approved HAProxy Runtime API port on each managed server

Bind a TCP profile to the registered address. The selected port and timeout apply to the managed HAProxy Runtime API. Container operations still enter the selected network namespace through the host-key-checked SSH connection. No raw socket or protocol credential is exposed by the profile UI.

[Assignment and rollback](../provider-profiles.md)
