# Preventive diagnostics

Identify the failure you want to see early and the time needed to prevent it. Separate a symptom users already experience from a leading signal that may become a problem. Start with [latency, traffic, errors and saturation](https://sre.google/sre-book/monitoring-distributed-systems/) for the critical operation, then choose a mechanism-specific indicator.

## Make the signal actionable

Compare similar traffic, data distribution and time of day. Use rates for counters, levels and trends for gauges, and the age of the oldest outstanding work for queues. Verify metric freshness, units and resets after restarts or promotions. Zero reported errors during a telemetry gap is not a healthy baseline.

| Leading indicator | Confirm before acting | Safer response |
|---|---|---|
| Free space shrinking faster than data growth | Log generation, failed archiving, inactive consumers, temporary files, oldest transaction | Estimate [time to reserve](capacity-and-resources.md). Preserve history needed for replication or recovery; fix the stalled consumer before removing its state. |
| Cleanup cannot keep up | Dead tuples or undo history, transaction age, vacuum or purge progress, blocking snapshots | Identify what holds the cleanup horizon. More workers cannot reclaim versions still visible to a reader. |
| Replication backlog grows across several intervals | Incoming versus applied work, I/O and locks, delay policy, receiver errors | Distinguish an expected delayed replica from a failing recovery candidate. Check whether catch-up fits the allowed window. |
| Backup jobs are green but the verified recovery point is aging | Artifact timestamp, log continuity, key availability and last successful restore | Rehearse on an isolated copy and measure [service recovery](reliability-and-recovery.md#objectives-versus-measurements). |
| Increasing retries while request volume is stable | Attempts per original request, useful completions, throttling and queue time | Limit retry fan-out and inspect the first error, not just the last timeout. |

**Example:** A replica is 18 GiB behind. New logs arrive at 12 MiB/s, and replay consumes 20 MiB/s. Under steady conditions it needs about 38 minutes to drain (18 × 1024 / 8 seconds). At 12 MiB/s replay the backlog will not shrink. Neither estimate tells you which customer writes are safe. Recalculate after changes in workload, and compare the result with the available recovery window.

Treat thresholds in product examples as starting points unless the product enforces them. Act when the forecast crosses the intervention lead time plus margin, when a hard limit approaches, or when the service objective is threatened. Verify that the trend reverses **and** normal work still completes. For active harm, switch to [incident response](incident-response.md).

Engine paths: [MySQL](../mysql/monitoring.md), [PostgreSQL cleanup](../postgresql/vacuum-and-maintenance.md), [MongoDB](../mongodb/monitoring.md), [Valkey](../valkey/latency-and-monitoring.md), [DocumentDB](../documentdb/architecture-and-operations.md).
