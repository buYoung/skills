# Data integrity and repair

Define the rule that must hold in the application, not only the database operation that failed. Ask for the authoritative record, key, time window and allowed exceptions. A plausible rule is a hypothesis until the domain confirms it.

## Prove the discrepancy

1. Align the comparison point. Use a consistent snapshot, common log position or reconciled event watermark. Allow for pending work, asynchronous projections, replica lag, TTL and late events. A missing projection does not prove a lost source write.
2. Compare both directions by stable ID: missing, extra, duplicate and changed records. Segment by tenant, state, currency and time where relevant. Counts can match while different rows are missing. Compare values and critical aggregates on the same basis.
3. Check the semantic rule. For example, if split payments are allowed, one order may have several captures. Compare successful captures and refunds by payment ID and currency against the ledger; exclude pending and voided entries as the business rule specifies. Do not infer payment from order status alone.
4. Bound the investigation. Start with a limited key range or isolated copy. A full count, checksum or validation can read the entire table or block work. State what sampling cannot prove.

## Repair without erasing good writes

Preserve the original, the suspect change set and evidence of later updates. If the faulty writer is active, [contain it](incident-response.md). Prefer restoring to a separate destination for comparison. Inventory triggers, stream consumers, caches and external effects; replaying a database row must not charge, ship or notify twice.

**Example:** A batch changed an address from A to B. A customer then changed it to C. A restore to A would destroy C. For every candidate, record the expected bad version, intended correction and evidence. Preview the affected keys and apply a conditional update only if the current version still matches the bad version. Comparing only the value B misses a legitimate B → C → B sequence. If history is ambiguous, isolate that key for reconciliation rather than force the write.

Check whether a version condition covers **all** writers. With asynchronous multi-Region writes, a local match may miss a valid remote edit. If necessary, isolate writes to the affected keys and prove convergence before repairing them.

Use an atomic transaction for coupled records where supported. Otherwise define a durable operation identity, retry-safe steps and compensation for partial success. Check affected counts and version conflicts per batch; stop on unexpected scope or a broken invariant. A zero-row update may mean a concurrent edit, not success. Rerun the comparison and verify unaffected samples, derived data and client-visible behavior.

[Example in DynamoDB](../dynamodb/backup-and-recovery.md#undoing-bad-writes-in-place): an incremental export describes a window, not every intermediate change. For an uncertain commit or duplicate delivery see [retry decisions](application-integration.md#unknown-write-outcomes).
