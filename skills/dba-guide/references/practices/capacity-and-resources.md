# Capacity, headroom and cost

Size for a workload at an acceptable latency and failure tolerance. Separate a current bottleneck from a future shortage. High utilization alone does not show which resource will exhaust first.

## Estimate the runway

Use the limiting volume or node, not the cluster average. Measure net growth across normal retention cycles and peak periods. Split persistent data and indexes from retained logs, temporary spills, failed cleanup and one-off changes.

`usable headroom = free space − operating reserve − peak additional space on that volume`

`time to reserve ≈ usable headroom / sustained net growth per unit time`

The estimate assumes roughly stable positive growth. Do not subtract a reserve already excluded from free space. For flat or negative trends, test peak steps and delayed cleanup instead. If headroom is already negative, the planned peak does not fit.

**Example:** 300 GiB free, 100 GiB reserved for operation and 120 GiB of additional space during an index build leave 80 GiB. At 20 GiB/day that is four days; at a plausible 40 GiB/day it is two. If expansion takes three days, defer or shrink the build until capacity is available. If a stalled replica is retaining logs, adding space buys time but does not resolve the cause.

## Match the resource to the limit

| Pressure | Check before scaling | Tradeoff |
|---|---|---|
| CPU or connection saturation | Useful throughput, queue age, work per call, parallelism, locks | More connections can raise contention; faster cores do not remove serialization. |
| Storage I/O | Read/write latency, queue depth, provisioned IOPS and throughput, bursts and checkpoints | More storage capacity need not improve throughput. Include maintenance and replay load. |
| Memory | Working set, concurrent operators, buffers, fragmentation and copy-on-write peaks | A per-sort allowance may be used many times per query or worker. A cache's dataset limit is not a process RSS limit. |
| Shards or service units | Hottest key, per-partition limits, request sizes, consistency, indexes and retries | Buying table-wide capacity may leave the hot key throttled. A new key changes reads and coordination costs. |

Compare peak demand against **remaining** capacity during maintenance and failover. For three equally loaded nodes at 60% each, redistributing evenly over two would imply about 90% per survivor before recovery overhead. This estimate does not apply to an asymmetric writer/reader topology or an immovable hot shard.

Compare alternatives at the same durability, freshness and service targets. Include replicas, backup retention, cross-region transfer, index maintenance, temporary migration overlap and retry amplification. Use measured units per successful operation and the actual Region's pricing, not an invented monthly bill.

Details: [PostgreSQL](../postgresql/configuration.md), [Couchbase](../couchbase/configuration-and-sizing.md), [Redis](../redis/memory-and-configuration.md), [DynamoDB](../dynamodb/capacity-and-performance.md) and [Cosmos DB](../cosmos-db/request-units-and-indexing.md).
