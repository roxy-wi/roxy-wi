# Select a pinned SMTP connection for email delivery

Assign an SMTP profile for the current group. Use port 465 for implicit TLS or 587 for STARTTLS. The sender address and recipients stay local. Certificate validation is mandatory. Test email uses the
active group; queued notifications and user invitations use the destination's
owning group. Unscoped system delivery retains the legacy SMTP settings
without selecting a group profile.

[Assignment and rollback](../provider-profiles.md)
