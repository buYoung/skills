# Reliability and recovery

## Objectives versus measurements

[RTO and RPO](https://docs.aws.amazon.com/wellarchitected/latest/framework/rel13-bp01.html) are workload requirements. **RTO** is the longest acceptable service interruption. **RPO** is how far back in time the recovered data may be relative to the disruption. Record the actual elapsed time and the recovered point separately. If a target is unknown, report the measurements and ask for the limit; do not declare a pass.

- Time from loss of service until the required workload is usable. Include detection, provisioning, retrieval, replay, access, reconnection, validation and warm-up where needed. Measure overlapping work on the critical path, not by summing concurrent steps.
- Establish the last consistent recoverable point from a verified backup/log chain and known transactions. Check for holes, partial operations and later legitimate writes. A backup interval or a replica lag sample is not proof of the loss window. For a bad write, recovery to before the mistake may still require replaying newer good changes.
- Example: with a 10-minute RTO, an 8-minute restore followed by 4 minutes of validation and 3 minutes of reconnecting clients misses the target by at least 5 minutes. If data is complete through 09:58 at a 10:00 disruption, the gap is two minutes; compare that with the separate RPO. A working endpoint proves neither result.

## Select a recovery path

A failed node with healthy authoritative copies may need failover. Replication can propagate an accidental delete perfectly: use an isolated point-in-time restore or historical images and [reconcile](data-integrity.md). For disposable cache data, a controlled rebuild may be better than restoration; first verify the source of truth and the backend's cold-cache capacity. Never assume a Redis deployment is disposable.

[Exercise recovery](https://docs.aws.amazon.com/wellarchitected/latest/framework/rel09-bp04.html) on a representative isolated target. Verify access to backups, logs and encryption keys in the failure scenario. Prevent restored jobs or consumers from producing external effects. Check the intended time boundary, schema, permissions, critical records and application round trips before redirecting traffic. Re-establish redundancy and backups. A test on a tiny dataset proves mechanics, not production recovery time.

## Promotion and failback

For a single-writer system, establish who controls promotion. Avoid competing with a managed or quorum-based controller. Before manual promotion, prove the former writer cannot accept conflicting writes, including after restart. If you cannot, do not promote on the strength of a timeout alone.

Compare durable received history, applied history and the last known committed boundary on the same lineage. Missing evidence means possible loss is unknown. If histories diverge, preserve both; do not discard logs, reset channels or rejoin a former writer before reconciliation. Check the candidate's ability to serve the workload, feed other replicas and sustain writes. In multi-writer systems, use the product's conflict, quorum and routing rules instead.

Once new writes start, switching back is another migration. Verify a single intended write path where required, replay or reconcile unknown outcomes, and prove convergence before failback. See [MySQL](../mysql/replication-and-ha.md#failover), [MariaDB](../mariadb/replication-and-ha.md#failover-and-switchover), [PostgreSQL](../postgresql/replication-and-ha.md#failover-and-switchover), [Redis](../redis/replication-and-cluster.md#consistency) and [DynamoDB](../dynamodb/global-tables-and-streams.md#failover-and-testing).

**Field lesson:** In the [GitLab database outage](https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/), a destructive action hit the primary instead of the secondary, a backup tool was incompatible with the server, and failure notifications did not arrive. Independently confirm the target's role, verify a fresh usable artifact and test the restore path rather than trusting silence from the backup job.
