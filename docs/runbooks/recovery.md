# Recovery and backup runbook

Status: Stub. Backup scheduling/off-host storage is operations-owned and is not
automated in the foundation slice; no backup container is included.

Before any production deployment, operations must provide:

- Scheduled PostgreSQL backups and off-host retention.
- MinIO/object-store snapshots or replication in the same recovery point window
  as the database.
- A restore rehearsal and recorded validation result.

## Scope warning

PostgreSQL metadata/chunks and MinIO objects must be restored as a pair. A
database restore without the corresponding object store leaves documents that
cannot be fetched; an object restore without the database leaves orphan objects.
Audit events, tenant rows, revoked keys, and retained `documents`/
`document_attempts` metadata are part of the database restore.

## Reference commands (stub; adapt to your secret store/host)

Use credentials from the host secret store, never command-line literals.

```bash
# Logical database backup (example; run on the host/ops runner)
docker compose exec -T paradedb pg_dump -U postgres -d "${POSTGRES_DB}" -Fc \
  > "/secure-backup/${POSTGRES_DB}-$(date -u +%Y%m%dT%H%M%SZ).dump"

# MinIO bucket mirror/snapshot (example; use configured mc alias from ops)
mc mirror --overwrite "local/${MINIO_BUCKET}" "/secure-backup/minio/${MINIO_BUCKET}"
```

Restore only into an isolated target, then validate:

1. Restore the database dump and MinIO objects into a scratch environment.
2. Run bootstrap/migrations and compare `alembic current` to the source.
3. Run `./scripts/integration-tests.sh --slice foundation --test smoke`.
4. Run `uv --directory backend run python -m app.cli verify-invariants`.
5. Check tenant/document counts, retained audit events, and a sample object
   fetch through the authenticated content endpoint before cutover.

## Recovery decisions

- Audit history is append-only; never disable the audit trigger to make a
  restore easier. Restore audit rows and preserve FK restrictions.
- Deprovisioned tenants remain retained metadata for audit/cleanup; do not
  silently delete their rows during recovery.
- If database and object snapshots cannot be aligned, prefer restoring an older
  consistent pair over mixing a newer database with older objects.
- Record the restore point, command output, and validation result in the
  operations evidence store; never place credentials or document content there.

This stub must be replaced with an environment-specific backup schedule and a
tested restore procedure before production acceptance.
