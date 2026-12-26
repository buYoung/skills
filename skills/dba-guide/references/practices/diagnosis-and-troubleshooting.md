# Diagnosis and troubleshooting

Use [cross-engine routing](../cross-engine.md#separate-the-layers-first) for the first split, then choose the lowest-cost observation that distinguishes the leading explanations. During live impact, [contain harm](incident-response.md) without waiting for a complete explanation.

## Localize the delay

Match the affected operation, tenant or key range, endpoint, traffic level and time interval. Compare a healthy interval or unaffected peer. Check for a rollout, batch, statistics refresh, failover or traffic shift. Correlation with a deployment suggests a test, not a cause.

| Observation | Competing explanations | Discriminating check |
|---|---|---|
| Slow application, short server executions | Pool queue, network, many calls per request, retries | Trace acquisition, attempts, execution and result transfer for the same requests. A server log omits attempts that never connected. |
| Many waiting sessions, little CPU | Lock chain, storage latency, waiting for replica acknowledgments | Group by wait type. Follow blockers to the root transaction and its age before considering cancellation. |
| Same statement, more work | Changed parameters, data skew, plan or cache change | Compare rows, pages, spills and plans for representative parameter values. If work per call is flat, inspect call volume. |
| Timeouts as throughput falls | Saturation or retry amplification | Compare original requests, database attempts, useful completions and queue depth. If attempts grow after failures, bound retries before adding capacity. |
| One tenant is slow, cluster averages look normal | Hot partition or tenant-specific query | Compare per-partition limits, latency and work share. More aggregate capacity may not reach that key. |

## Check the measurement

- A percentile describes a distribution. Do not subtract independent p99s or compare a client tail to a server average as if they were the same request. Include failed attempts and sampling gaps.
- Difference cumulative totals over comparable windows. For a statement, use change in total execution time divided by change in calls when the latter is positive. Do not difference means or gauges. Discard intervals crossing restarts, resets, evictions or identity changes.
- Start with existing telemetry, not full tracing. Limit the time, scope and output of new probes; a small result limit does not bound the work scanned. Redact literals and identifiers as needed.

**Example:** After a deployment, one checkout trace takes 910 ms: 790 ms acquiring a connection, 40 ms in SQL and 80 ms elsewhere. That localizes the wait, not the cause. Inspect connection hold time and transaction age. A pool held across a remote call suggests narrowing the [transaction boundary](application-integration.md); a chain of blocked updates instead points to [lock waits](../mysql/transactions-and-locking.md#diagnosing-lock-waits). Verify that acquisition time and checkout errors fall without moving the queue into the database.

Evidence paths: [PostgreSQL wait events](../postgresql/monitoring.md#wait-events), [MongoDB latency triage](../mongodb/monitoring.md#latency-triage), [Redis slow log](../redis/latency-and-monitoring.md#slow-log), [DynamoDB throttling](../dynamodb/capacity-and-performance.md#throttling-diagnosis).
