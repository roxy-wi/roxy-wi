# Use an AMQPS profile across RabbitMQ publishers and workers

Select one system profile in group 1 to switch the broker to verified AMQPS. Host, port, credentials and TLS options come from a single revision. The existing vhost setting is retained. Detach to resume local or environment connection settings. Restart long-running clients after switching.

[Assignment and rollback](../provider-profiles.md)

AMQPS applies to the web process, notifications, event consumers, command publishers,
Keepalived probes and the operations queue. Agent installation uses the separate
local AMQP settings. The external installer cannot export a TLS context and
must never forward the system profile password as a plain AMQP credential.
