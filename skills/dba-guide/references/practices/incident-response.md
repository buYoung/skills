# Containing a database incident

Start with what is failing **now**: which operations, tenants, keys, nodes or Regions, since when, and whether acknowledged writes may be wrong, lost or duplicated. Compare an unaffected path. Preserve the time window, request IDs, errors, topology, replication positions and recent changes before restart or reset, when that does not delay urgent containment. Keep sensitive data out of the evidence.

## Pick the first protective action

| Evidence | First decision | Do not assume |
|---|---|---|
| A faulty job is still modifying rows | Pause or isolate that writer if authorized. Preserve before-images and later valid writes. Scope a [targeted repair](data-integrity.md). | A full restore over the live database is the fastest safe fix. |
| A deployment filled the connection queue | Bound admission or pause nonessential work; check retries and transaction hold time. Reverting code requires schema compatibility. | More connections increase service capacity. |
| New DDL is queued behind a long transaction and unrelated traffic queues behind it | Confirm the wait chain and stage of the change. Withdrawing the queued change may release traffic with less harm than terminating the root transaction. | Canceling a running build or a large transaction is instantaneous or leaves no cleanup. |
| A writer is unreachable | Distinguish a network partition from a failed process. Check who can still write and which replica has the necessary history. For managed HA, inspect the provider's operation first. | Failure of one client proves the writer is dead or a second promotion is safe. |
| Storage will fill before recovery or expansion completes | Identify the growing component and throttle its producer when safe. Protect the logs, snapshots and replicas needed to recover. | Deleting database-managed files is a safe way to make space. |

Give a bounded intervention, its downside, and the signal that would make you stop. If authority, write ownership or recoverability is unclear, state the blocker and the next safe observation. Preserve a working read path only if its freshness and permissions still meet the request's needs.

## Verify before declaring recovery

Track useful completions, latency, errors and backlog while restoring load gradually. Verify writes and reads through the actual client path, identify unknown outcomes and reconcile them. Check that replicas, downstream consumers and backups are recovering. A green database endpoint with a growing retry queue is not recovery. Only then distinguish the trigger from the conditions that amplified it and propose a technical safeguard with a way to verify it.

**Field lesson:** [GitHub's October 2018 incident](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/) began with a brief network partition. The two sites then held different writes. Reversing routing after connectivity returned would not have reconciled them. Before failback, prove that the intended writer contains the required history or keep both histories intact for reconciliation. See [recovery decisions](reliability-and-recovery.md#promotion-and-failback).
