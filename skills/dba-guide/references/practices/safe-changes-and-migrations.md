# Safe changes and migrations

Match the depth to the risk. A local experiment, an online index build and replacing the writer of a live service require different evidence. For an upgrade, inspect the supported route, intermediate versions, provider limits and client compatibility in the version files. A supported upgrade is not necessarily reversible.

## Before changing state

- Confirm the exact target, current schema/configuration, writer and consumers, including older application instances, jobs and change streams. Establish how to recognize success, who or what can still write, and which step first makes old clients or old data unsafe.
- Estimate locks at start **and completion**, scan or rewrite work, peak temporary space, log volume, replica apply capacity and recovery time. Rehearse with representative data and concurrent traffic. For a destructive change, verify a recoverable copy and the path for preserving subsequent writes.
- Define stop conditions from the workload: unacceptable lock queues, user errors or latency, replication backlog beyond a safe recovery window, disk reserve consumed, any unexplained invariant failure. Do not invent universal thresholds. If there is no safe stop or recovery path, hold the change and identify the missing evidence.

## Example: replacing a populated column

1. **Expand.** Add a compatible field. Check the actual algorithm and locks for the engine and version. Keep old readers working. Where supported, fail fast on lock acquisition rather than waiting behind a long transaction.
2. **Maintain both forms.** Decide which representation is authoritative. Make updates atomic when possible. Otherwise record changes durably, apply them idempotently and reconcile missed updates. An old writer that updates only the old field can make the new field silently stale.
3. **Backfill.** Page by a stable key with a checkpoint. Compute from the current source or condition on the observed row version so a stale batch cannot overwrite a fresh write. Commit bounded batches. Pause on rising lag or lock queues; resume only after the cause clears. Recheck skipped and concurrently updated rows.
4. **Cut over.** Compare the same logical snapshot and [invariants](data-integrity.md). Cover writes in flight using a proven catch-up barrier or a bounded write pause. Try a limited read path, then switch the authoritative write path once. Check old and new clients, errors, lag, result semantics and load.
5. **Contract later.** Remove the old representation only after old consumers are gone and the reversal window has closed.

## Rollback is a data question

Before new-only writes, reverting readers can be enough if the old representation is still current and compatible. After new-only writes, switching back may discard them. Reconcile or reverse-replicate those writes with verification, or repair forward. Restoring an old snapshot is not rollback unless the intervening writes have been accounted for. If a change is interrupted, inspect actual state and invalid or partial objects before retrying.

**Engine trap:** [MySQL online DDL](https://dev.mysql.com/doc/refman/8.4/en/innodb-online-ddl-performance.html) can still wait for exclusive metadata access. See [MySQL live schema changes](../mysql/schema-and-indexes.md#changing-a-live-schema) and [PostgreSQL safe DDL](../postgresql/transactions-and-locking.md#safe-ddl-patterns) for different lock controls. For a key change, check [Cosmos DB migration](../cosmos-db/nosql-modeling-and-partitioning.md) or [DynamoDB modeling](../dynamodb/data-modeling.md); a new destination may require replicating deletes as well as inserts and updates.
