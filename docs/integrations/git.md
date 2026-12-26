# Pin Git backup jobs to an approved SSH remote

Use the host, port and SSH login of the configured repository. The server must already trust the Git host key. The existing deploy key remains separate. Apply the saved Git backup job after changing or detaching the profile. A remote cron job cannot observe a profile change or disablement until redeployment. The profile path pins the push destination and requires host key verification.

[Assignment and rollback](../provider-profiles.md)
