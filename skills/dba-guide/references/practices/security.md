# Database access and sensitive data

Identify the effective principal, target environment, required operation and smallest data scope. Distinguish service control-plane permission from rights inside the database. Access to change a cluster is not equivalent to a query grant; a snapshot or exported copy may expose data independently of both.

## Diagnose without widening access

- For an access failure, distinguish connectivity, TLS peer verification, authentication and authorization. Check the actual endpoint, database, session role and inherited grants before changing a policy. A test as the owner does not verify the application role.
- Prefer aggregate counters, query fingerprints, sanitized plans and synthetic examples to dumps or raw traces. Remove credentials, tokens, connection strings, customer values and identifying key names. A plan can expose literals. If skew matters, preserve types, lengths, distributions and correlations without disclosing the values.
- Detailed tracing can raise I/O and capture sensitive data. Limit collection to the necessary scope and duration, restrict access to the output, and restore the original logging level. If a secret has been exposed, redacting the copy does not revoke it.

## Prove both allowed and denied behavior

**Example:** A reporting client needs totals for one tenant, not unrestricted order rows. Grant access to a constrained interface or use the product's supported row restrictions. Verify a permitted result, another tenant's denial, and denial of writes and direct base-table access as the actual client. Check owner or elevated-role bypasses, default privileges for future objects, and reused sessions where tenant context could leak.

Separate runtime, migration, backup and diagnostic privileges. If temporary access is required, bound it to the operation and verify removal. Test backup restoration on an isolated target with real permission boundaries, including access to the key used by the backup. Disable outbound jobs and protect or mask sensitive copies before allowing broader use. Masking a display is not equivalent to restricting access to the underlying data.

## Change credentials without stranding clients

Where overlap is supported, introduce the replacement, validate a **new** connection, migrate pools and background jobs, check usage of the old identity, then revoke it and verify rejection. An existing healthy connection may never have tried the new secret. If overlap is impossible or compromise is suspected, weigh service interruption against continued access; do not restore a compromised credential as rollback.

Use the product's actual controls: [PostgreSQL roles and row policies](../postgresql/security.md), [MySQL](../mysql/security.md), [MongoDB](../mongodb/security.md), [Redis ACLs](../redis/security.md), [Cosmos DB key usage checks](../cosmos-db/operations.md#security) and [DynamoDB](../dynamodb/security-and-monitoring.md).
