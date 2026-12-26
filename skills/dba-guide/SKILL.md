---
name: dba-guide
description: Use for database questions and engineering decisions in MySQL, MariaDB, PostgreSQL, MongoDB, Amazon DocumentDB, Azure Cosmos DB, Couchbase, Redis, Valkey, Memcached and Amazon DynamoDB, including RDS, Aurora, ElastiCache and MemoryDB. Covers schema, document, key and partition design, indexes, EXPLAIN and query tuning, transactions, isolation, MVCC, locks and deadlocks, replication, sharding and consistency, backup, PITR and recovery, authentication, privileges, TLS, auditing, configuration, upgrades, end of support and compatibility. Use to diagnose incidents, slow queries and growth, interpret monitoring data, plan capacity and cost, review migrations and data repairs, assess failover or restore readiness, and decide whether a change is warranted. Account for version and deployment constraints, risk and verification. Includes pools, retries and caches where they affect the database. Writing, converting or type-checking Kysely queries belongs to kysely-converter.
license: MIT
---

# DBA Guide

Give engine-specific judgment for designing, operating, and diagnosing databases. Base each answer on the product, deployment, and server version actually in use, and on evidence from that server when it is available.

## Start with the Decision

For a concept or syntax question, answer directly with the mechanism and the relevant exception. For a design or operational decision, identify the outcome to protect, the evidence that would change the choice, and the lowest-risk option, including leaving the system alone. Explain unfamiliar terms through their consequences for the user.

- **Live impact or suspected corruption:** start with [incident response](references/practices/incident-response.md). Give the immediate protective step and its tradeoff before a version survey or long-term fix. If the target or safe action is uncertain, say what to hold and which observation resolves it.
- **Unclear source of a symptom:** [separate the layers](references/cross-engine.md#separate-the-layers-first), then test competing explanations. Do not assume the database is the bottleneck.
- **Proposed change:** distinguish review from execution. A request for advice is not permission to alter a live database. Before a consequential action, check [decision and safety principles](references/practices/engineering-principles.md), then the relevant practice and product sections.

## Establish the Target

1. Identify the product and deployment: self-managed, container, Amazon RDS, Aurora, ElastiCache, MemoryDB, MongoDB Atlas, Couchbase Capella, a Cosmos DB API or Azure DocumentDB, or an Amazon DocumentDB instance-based or elastic cluster. Managed services can remove settings, privileges, and diagnostics. Before recommending a command or setting, check the engine's `managed-services.md` where listed below. For DocumentDB, Cosmos DB and DynamoDB use the service-specific topics and version index instead.
2. Establish the server version from the first available evidence: output from the user's server, then the engine version in infrastructure code or the managed console/API, then the user's statement. A driver, client, or ORM version is not the server version. Managed version labels do not always match the upstream series: Aurora MySQL version 3 is 8.0-compatible, ElastiCache 7.1 for Redis OSS is compatible with Redis OSS 7.0, and ElastiCache 8.2 for Valkey is upstream Valkey 8.1 plus valkey-search. Map the label through the product's index before choosing a version file. Ask for the command output below when the answer depends on it.
3. When the answer depends on a release, open the product's `versions/index.md` and compare:
   - Covered series: read that series' file. For an upgrade, read every series file from source to target.
   - A release between covered series without a file of its own (for example MySQL 9.0 to 9.6 or 26.7, MariaDB rolling releases between long-term series, Redis 7.0 or 8.4): the index names the file that carries its changes and gives its support status. Where the index says nothing, treat facts from the neighboring files as unverified for that release.
   - Older than the covered range: say the series is outside the covered range and, where the index says so, out of support. Apply only version-independent guidance, name the official release notes to check, and give the upgrade path from the index after any immediate containment advice. Do not attribute newer defaults to the older server.
   - Newer than the covered range: read the official release notes for the newer series before stating version-specific facts, and say that the references stop at the covered range. If the notes cannot be read, answer from the newest covered file and mark which statements are unverified for the user's version.
   - Unknown: answer the version-independent part, mark which conclusions depend on the version, and give the command that settles it.

   On a managed service, offered versions and support dates follow the provider's calendar. Take them from the index or `managed-services.md`, and give both dates when they differ from the vendor's. Support dates, newest patches, and offerings in the references are as of the check date in each file (2026-11-27 or later); when the user's date or reported release is later, say so and name the lifecycle page from the index's Sources.
4. Collect the workload facts the decision depends on: data size and growth, read/write mix, latency and consistency requirements, RPO/RTO, change windows, and replication topology.

| Product | Version evidence | Directory |
|---|---|---|
| MySQL | `SELECT VERSION(), @@version_comment;` RDS patch version: `SELECT mysql.rds_version();` Aurora: `SELECT AURORA_VERSION();` | [mysql](references/mysql/versions/index.md) |
| MariaDB | `SELECT VERSION();` (the string contains `MariaDB`) | [mariadb](references/mariadb/versions/index.md) |
| PostgreSQL | `SHOW server_version_num;` or `SELECT version();` Aurora: `SELECT aurora_version();` | [postgresql](references/postgresql/versions/index.md) |
| MongoDB | `db.version()` and `db.adminCommand({getParameter: 1, featureCompatibilityVersion: 1})` on every member | [mongodb](references/mongodb/versions/index.md) |
| Amazon DocumentDB | `EngineVersion` from `aws docdb describe-db-clusters`; patch level from `db.runCommand({getEngineVersion: 1})`. Do not read compatibility from `db.version()` or `buildInfo` | [documentdb](references/documentdb/versions/index.md) |
| Azure Cosmos DB | API, capacity mode, and the MongoDB (RU) `apiProperties.serverVersion` from `az cosmosdb show`. Azure DocumentDB (formerly vCore-based Cosmos DB for MongoDB) is a separate cluster service that `az cosmosdb show` does not find; its MongoDB version is on the cluster's Overview page. Neither is Amazon DocumentDB | [cosmos-db](references/cosmos-db/versions/index.md) |
| Couchbase | `GET /pools` on port 8091 (`implementationVersion`) or `SELECT RAW DS_VERSION();`; during an upgrade, `clusterCompatVersion` from `/pools/default/terseClusterInfo` | [couchbase](references/couchbase/versions/index.md) |
| Redis | `INFO server` (`redis_version`); a `server_name:valkey` line means the server is Valkey | [redis](references/redis/versions/index.md) |
| Valkey | `INFO server` (`valkey_version`; `redis_version` stays at the compatibility value `7.2.4`) | [valkey](references/valkey/versions/index.md) |
| Memcached | `version` or `stats` (`version`) | [memcached](references/memcached/versions/index.md) |
| Amazon DynamoDB | No server version. Record the global tables version and capacity settings from `describe-table`, the CLI or SDK release, and for DynamoDB local the `Version:` line of its startup log | [dynamodb](references/dynamodb/versions/index.md) |

Each index also shows how to read the engine version on the managed services and how to interpret the output.

## Route by Decision

Use the closest practice for judgment and the product reference for exact commands, limits and guarantees. Follow a second link only when it affects the decision. Examples and numerical thresholds are illustrative unless the product reference identifies a documented limit. Do not load every practice or turn this table into a response template.

| Decision | Practice |
|---|---|
| Is intervention warranted? Which option preserves the most choices? | [Engineering principles](references/practices/engineering-principles.md) |
| What would distinguish a slow query from blocking, queues or retries? | [Diagnosis](references/practices/diagnosis-and-troubleshooting.md) |
| Which optimization pays for itself, and how would we detect a regression? | [Performance](references/practices/performance-optimization.md) |
| Which access paths and invariants should shape the data? | [Data modeling](references/practices/data-modeling.md) |
| What should we protect or stabilize first during a failure? | [Incident response](references/practices/incident-response.md) |
| Can this DDL, backfill, upgrade or cutover proceed or be reversed? | [Safe changes and migrations](references/practices/safe-changes-and-migrations.md) |
| What was lost, duplicated or incorrectly changed? Can it be repaired safely? | [Data integrity](references/practices/data-integrity.md) |
| Can we promote this replica or meet the recovery objectives? | [Reliability and recovery](references/practices/reliability-and-recovery.md) |
| When will capacity run out? Which resource or cost changes first? | [Capacity and resources](references/practices/capacity-and-resources.md) |
| How can we inspect data, grant access or rotate credentials safely? | [Security](references/practices/security.md) |
| How do pools, transaction scope, retries, ORM behavior and caches interact? | [Application integration](references/practices/application-integration.md) |
| What early signal merits action before an outage? | [Preventive diagnostics](references/practices/preventive-diagnostics.md) |

## Route by Topic

Read the product's topic file for the question, then the version file when a default, syntax, or removal matters. Topic files live in `references/<directory>/`:

| Question | MySQL, MariaDB, PostgreSQL | MongoDB, Couchbase | Redis, Valkey |
|---|---|---|---|
| Schema, document, or key design | `schema-and-indexes.md` | `data-modeling.md` | `data-modeling.md` |
| Indexes, execution plans, query tuning | `query-plans.md`, `schema-and-indexes.md` | MongoDB `indexes-and-query-plans.md`; Couchbase `indexes-and-queries.md` | `latency-and-monitoring.md` (slow commands, big keys) |
| Transactions, isolation, locks, deadlocks | `transactions-and-locking.md` | MongoDB `transactions-and-consistency.md`; Couchbase `transactions-and-durability.md` | `data-modeling.md` (atomicity, `MULTI`, scripts) |
| Replication, HA, failover, sharding | `replication-and-ha.md` | MongoDB `replication-and-sharding.md`; Couchbase `replication-and-xdcr.md` | `replication-and-cluster.md` |
| Backup, restore, PITR | `backup-and-recovery.md` | `backup-and-recovery.md` | `persistence-and-recovery.md` |
| Memory, storage, connections, durability settings | `configuration.md` | MongoDB `configuration.md`; Couchbase `configuration-and-sizing.md` | `memory-and-configuration.md` |
| Authentication, privileges, TLS, auditing | `security.md` | `security.md` | `security.md` |
| Monitoring, slow queries, latency | `monitoring.md` | `monitoring.md` | `latency-and-monitoring.md` |
| Managed service differences | `managed-services.md` | `managed-services.md` | `managed-services.md`; Redis licensing in `licensing.md` |

PostgreSQL adds `vacuum-and-maintenance.md`. Valkey topic files cover what differs from Redis OSS 7.2 and link to the Redis file for the shared mechanism, so a Valkey question usually needs both.

The other products have their own file sets:

| Product | Files |
|---|---|
| Amazon DocumentDB | `compatibility.md` (MongoDB API support per engine version, transaction limits), `data-modeling-and-indexes.md` (indexes, planners, explain), `architecture-and-operations.md` (instances, endpoints, failover, backup, parameter groups, security, monitoring) |
| Azure Cosmos DB | `apis.md` (which API and offering; read first), `nosql-modeling-and-partitioning.md` (partition keys, transactions, concurrency), `request-units-and-indexing.md`, `consistency-and-replication.md`, `operations.md` (backup, security, monitoring, 429s), `mongodb-compatibility.md` (RU offering and Azure DocumentDB), `emulator.md` |
| Amazon DynamoDB | `data-modeling.md`, `capacity-and-performance.md`, `transactions-and-consistency.md`, `global-tables-and-streams.md`, `backup-and-recovery.md`, `security-and-monitoring.md`, `dynamodb-local.md` |
| Memcached | `guide.md`, `managed-services.md` |

For Amazon DocumentDB, Cosmos DB for MongoDB (RU), and Azure DocumentDB, start from `documentdb/compatibility.md` or `cosmos-db/mongodb-compatibility.md`; MongoDB's version files and defaults do not apply to these services, and the MongoDB topic files hold only the shared semantics. For symptoms that could come from several layers, or systems that combine products, start with [cross-engine routing](references/cross-engine.md).

## Work from Evidence

- Lead with the recommendation or the missing fact that blocks it. Distinguish observations from hypotheses. Give the smallest discriminating check and explain how its results change the next step. During an incident, separate containment from root-cause work.
- Prefer bounded, read-only evidence. Even reads can block, consume capacity or expose sensitive values. Flag execution, locks, rewrites, restarts, failovers and deletions before suggesting them; give a safer check or rehearsal.
- For a consequential change, state the expected benefit, cost, failure mode, observable stop condition and verification against the original workload. Say when rollback stops being safe and what preserves later writes. Do not claim a recovery objective was met from a backup status or a restore duration alone.
- Keep these kinds of statement apart: documented guarantees, defaults of a specific version, results observed on official images, results from the user's system, and your own inference. Claim a performance improvement only from comparable before/after measurements.
- Carry the references' markers into the answer when a conclusion rests on them: where a reference gives a way to check (a command, a console item, or an official page) instead of a fact, pass that check to the user rather than stating an outcome; "inference" and "guideline" are reasoning or thresholds the vendor does not state; "container" results were observed on an official image on the check date, not on the user's server. Attribute them to the reference ("the guide records this on the official 8.4.13 image"); do not present them as a test you ran. Results from the Cosmos DB emulator or DynamoDB local are not service behavior.
- When a fact needed for the answer is not in the references and cannot be confirmed from official documentation, say so instead of filling the gap.

## Boundaries

- Kysely query code (writing, converting from SQL, refactoring, type errors) belongs to `kysely-converter`. When a slow or failing Kysely query needs engine work, use this guide for the plan, indexes, locks, and settings, and `kysely-converter` for the TypeScript change.
- Application, ORM, and driver code are in scope only where they change what the server does: transaction boundaries, isolation, connection pooling, retries, cache behavior, and read preference.
- For a move between products, such as MySQL to MariaDB, MongoDB to DocumentDB or Cosmos DB, or Redis to Valkey, find the target's compatibility section in the [move table](references/cross-engine.md#moving-between-products), then read the target's version files.

## Coverage Record

The [engineering guidance](updates/2026-12-26-engineering-judgment.md) uses worked examples and public incidents, not observations from the user’s environment. Product reference facts were checked against official sources on 2026-11-27, and items marked with a later date were checked again on that date; each `versions/index.md` ends with its sources, and many topic files list their own. [The coverage record](updates/2026-11-27-initial-coverage.md) lists the official images that were run, with digests, and what rests on documentation only: Amazon DocumentDB, Cosmos DB and DynamoDB service behavior, the managed services, and multi-node behavior such as elections, rebalancing, and failover. [The refresh record](updates/2026-12-23-refresh.md) lists the sources re-read and the images run on 2026-12-23.
