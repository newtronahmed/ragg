# Hybrid RAG & NLP Extraction Platform

Implementation of the revised PRD using spec-driven, evidence-based delivery.

## Documents

- Revised PRD: `PRD & Solution Architecture_ Hybrid RAG & NLP Extraction Platform (Revised).md`
- Decision record: `rag-verification/DECISIONS.md`
- Verification evidence baseline: `rag-verification/REPORT.md`
- Project spec: `specs/00-project-spec.md`
- Foundation slice spec: `specs/01-foundation-slice.md`
- Foundation plan: `specs/01-foundation-plan.md`
- Foundation tasks: `specs/01-foundation-tasks.md`
- Review workflow: `docs/review-workflow.md`
- Contribution and PR workflow: `CONTRIBUTING.md`
- Bootstrap runbook: `docs/runbooks/bootstrap.md`
- Provisioning/deprovisioning runbook: `docs/runbooks/provisioning.md`
- Recovery/backup stub: `docs/runbooks/recovery.md`

## Local development commands

Copy `.env.example` to `.env` and set local-only credentials before running stack commands.

```bash
# Stack
docker compose up -d paradedb redis minio
docker compose down -v

# Database bootstrap and migrations
./scripts/bootstrap-db.sh
uv --directory backend run alembic upgrade head

# Backend quality and tests
uv --directory backend run ruff format --check .
uv --directory backend run ruff check .
uv --directory backend run mypy app
uv --directory backend run pytest tests/unit -q
./scripts/integration-tests.sh --slice foundation

# Release gates
./scripts/run-gates.sh --slice foundation
```

No real credentials or external service keys belong in this repository.
