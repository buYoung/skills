# Application behavior at the database boundary

Follow one business operation through pool acquisition, database calls, transaction completion, result transfer, cache activity and retries. Separate time holding a connection from time running statements. Use the engine reference for transaction semantics and driver documentation for cancellation and retry behavior.

## Pools and transaction lifetime

Budget by actual destination. Add the possible concurrent connections from all processes, workers, jobs and rolling deployments that can reach that server. Leave room for administration, replication and recovery. With a proxy, distinguish client connections from backend sessions; long transactions or session state can defeat multiplexing.

**Example:** 20 instances with pools of 15 allow 300 client connections, not 15. During a rollout 25 instances allow 375. If the backend can safely dedicate only 240 sessions and there is no multiplexing, increasing each pool worsens the mismatch. Compare checkout waits with transaction age and active database work. For sustained traffic, 200 checkouts/s × 0.25 s average hold time implies about 50 checked-out connections on average, not a safe maximum for bursts.

Check for leaked connections, lazy ORM queries per row, and remote calls inside a transaction. Moving a call outside the transaction changes ordering and atomicity. Preserve the business guarantee, for example by committing a durable outbox record alongside the change and making delivery retry-safe. Limit admission and queue time instead of letting every caller wait past its deadline.

## Unknown write outcomes

- A deadlock victim or serialization failure may require retrying the **whole** transaction, including its reads. Determine what the engine aborted: [InnoDB lock wait timeout](../mysql/transactions-and-locking.md#lock-wait-timeout) can leave earlier work active. Clean up transaction state before reusing a connection.
- A timeout while committing does not prove failure. Check the authoritative outcome with a durable request ID; an asynchronously updated replica or cache cannot prove absence. For retryable operations, bind the ID to the intended request and outcome atomically. A new ID on each retry defeats deduplication. If the outcome cannot be established, [reconcile](data-integrity.md) before repeating a non-idempotent effect.
- Retry transient failures at one layer, within a deadline and attempt budget, with backoff and jitter. Two layers allowing three attempts each can generate nine calls. A client timeout does not necessarily cancel work on the server. See [AWS on timeouts and retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/).

## Freshness and cache failure

When an update appears lost, first check the authoritative record and the actual read route. If a fresh read is required, use an appropriate consistency mode, a session guarantee or a bounded catch-up wait with a safe fallback. A fixed sleep does not prove replication has caught up.

Deleting a cache key before commit can let a reader refill it with the old value. Even post-commit invalidation can race an earlier read; use versions or bypass the cache where stale data is unsafe. On simultaneous misses, combine equivalent in-flight reads, stagger expiry and cap origin load. Serve stale data only where the operation permits it. See [Redis consistency](../redis/replication-and-cluster.md#consistency), [Memcached](../memcached/guide.md) and [Cosmos DB](../cosmos-db/consistency-and-replication.md).
