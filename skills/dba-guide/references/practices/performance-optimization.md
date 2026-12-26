# Performance optimization

Tune the resource limiting useful work. Specify the objective: fewer late requests, more completions per second, a shorter batch, or lower cost at the same quality. A low average is not a substitute for a tail-latency target.

## Select the work to remove

- Compare total time, call count, tail latency and resource use by query shape. A 5 ms lookup repeated 1,000 times per second consumes 5 statement-seconds per second, versus 0.5 for a 500 ms query once per second. These are cumulative durations, not CPU seconds. The slower query can still matter more if it blocks writes.
- For high call counts, inspect request fan-out, ORM loading, retries and cache misses. For high cost per call, distinguish waiting from execution. More memory will not release a blocking transaction.
- Compare estimates with actual rows per loop and total work. Find the first material mismatch, then check data skew, statistics and parameter variation. Check reads, spills, sort order and result size even with an index. An execution plan is not a benchmark.
- Get estimates first. An executing plan can write, lock, exhaust I/O or invoke external effects. Prefer a representative copy for costly probes. See [PostgreSQL plans](../postgresql/query-plans.md#getting-the-plan) and [MongoDB explain](../mongodb/indexes-and-query-plans.md#read-explain-output).

## Decide against a plausible fix

A dashboard returns 90% of a small collection. A scan can be cheaper than reading an index and fetching nearly every document. The same predicate for a rare state may favor an index. Compare representative values, sort, projection and limit; do not force the rare-state plan on every call. A covering index may avoid fetches but increases storage, cache demand, write amplification and build cost.

When the candidate is a cache, establish acceptable staleness, invalidation and cold-start load first. When it is a larger instance, identify which saturated resource it increases and whether a hot partition or a serialization point remains.

## Prove or abandon the change

Keep data distribution, arrival rate, concurrency, cache state and measurement window comparable. Verify results and ordering before comparing timing. Measure read tails, timeouts, write cost, replication backlog and cost per successful operation. A lower p99 obtained by rejecting slow requests is not a win. If the change misses the objective, moves the bottleneck to a critical path or exceeds the agreed budget, stop expansion and [reverse safely](safe-changes-and-migrations.md).
