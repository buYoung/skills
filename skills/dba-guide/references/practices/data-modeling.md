# Data modeling from access patterns and invariants

Begin with one important read and one important write. Name the owner of each fact, identity and uniqueness boundary, update frequency, expected distribution, retention, ordering and what has to change atomically. Estimate both the typical case and the largest tenant, object or collection.

## Choose the boundary

| Choice | Works when | Failure to check |
|---|---|---|
| Normalize and enforce constraints | Many writers share mutable facts; updates must agree immediately | Join fan-out, missing supporting indexes, lock order, cost of validating existing rows |
| Embed a bounded aggregate | The data is read and updated together and fits one atomic unit | An unbounded child array, hot parent, growing item cost or conflicting updates |
| Maintain a derived view | Read shape differs from the system of record and lag is tolerable | Missing events, out-of-order updates, replay cost and a missing rebuild path |
| Split a hot key | One partition cannot serve peak demand | Scatter reads, deduplication, coordination needed for uniqueness, counter or ordering guarantees |

A key distributes the **traffic**, not just the rows. A time bucket bounds history but does not spread a single device's writes within the active bucket. Shard further only if evidence warrants the fan-out. Check the engine's transaction scope and secondary-index consistency before choosing where to enforce a rule.

## Example: an order and its changing customer

Keep the recorded price and shipping address as facts of the order if history must survive edits to the customer profile. Reference the current customer for live account state. Do not copy a revocable permission into an eventually consistent order projection and then use it to authorize access.

For a customer's latest 50 orders, consider a customer-scoped key and an order by time with a stable ID tie-breaker. Test pagination when timestamps collide and new orders arrive. If one large customer requires multiple partitions, merge ordered candidates with a cursor per partition and define whether results represent a snapshot or a moving feed. A single timestamp cursor can skip ties.

Validate with skewed data, concurrent writes and deletions. Check duplicate prevention and [business invariants](data-integrity.md), not only query time. Plan the [transition](safe-changes-and-migrations.md) for older readers and existing rows.

Engine specifics: [InnoDB keys](../mysql/schema-and-indexes.md#primary-keys), [MongoDB documents](../mongodb/data-modeling.md), [DynamoDB access patterns](../dynamodb/data-modeling.md#access-patterns-first), [Cosmos DB partitions](../cosmos-db/nosql-modeling-and-partitioning.md), [Couchbase](../couchbase/data-modeling.md).
