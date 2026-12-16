# Bind imported certificate renewal lookups to an ARI transport profile

Use the system HTTPS profile for the public Let's Encrypt directory and renewalInfo requests. Only same-origin HTTPS discovery is accepted in profile mode. No account or renewal secret is required. Disabled profiles retain the existing lifetime-based scheduling fallback.

[Assignment and rollback](../provider-profiles.md)
