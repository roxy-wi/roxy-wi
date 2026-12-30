# Pin Apache statistics access to the selected server

The profile supplies the statistics port and HTTP Basic credentials. The existing statistics page and parser stay in effect. For managed containers the request travels through the existing SSH namespace probe. Direct mode uses the existing HTTP transport and requires a trusted network.

[Assignment and rollback](../provider-profiles.md)
