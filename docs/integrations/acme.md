# Select the production ACME directory for Certbot issuance

A root-managed HTTPS profile pins the production ACME directory for local DNS and remote standalone issuance. The default directory remains available when detached. A dry run always uses the normal Certbot staging path and never sends test requests to the production issuer. An existing ACME account may need separate registration at another issuer.

[Assignment and rollback](../provider-profiles.md)
