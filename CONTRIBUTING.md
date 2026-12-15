# Contributing

## Branches and commits

- Short-lived branches off the default branch, merged by pull request.
- [Conventional Commits](https://www.conventionalcommits.org/):
  `feat(foundation): ...`, `fix(ingestion): ...`, `docs(spec): ...`,
  `test(retrieval): ...`.
- Where practical, commit the failing test before the implementation so the
  history shows red, then green.
- Do not push, open pull requests, or send external messages without explicit
  human approval from the repo owner.

## Pull requests

Every pull request:

- links the spec and task/acceptance-criteria IDs it implements or amends;
- changes the spec/decision record in the same pull request if behavior changed
  (`specs/`, `rag-verification/DECISIONS.md`, revised PRD);
- passes `./scripts/check.sh` and, for the relevant slice, the integration gate
  command from the task spec;
- includes verification command output or a committed evidence summary under
  `evidence/` (no secrets/environment values);
- records independent review in `docs/reviews/` using
  `docs/reviews/TEMPLATE.md` (reviewer model `commandcode/z-ai/glm-5.3-flash`,
  read-only) — AI review supplements, never replaces, human/CODEOWNER review;
- updates the task checkbox/evidence only after command output proves completion.

Human/CODEOWNER review is required for `specs/`, `rag-verification/DECISIONS.md`,
`.github/`, database migrations, and the bootstrap script (see
`.github/CODEOWNERS`).

## Specs and decisions

- Specs live in `specs/` and are numbered by slice.
- Task IDs and acceptance criteria are stable; update the spec first when a
  contract changes because a measurement contradicts a plan.
- Lasting architectural decisions are recorded in `rag-verification/DECISIONS.md`
  (amendments append/update with evidence); do not edit historical evidence
  files in `rag-verification/results/` or `REPORT.md`.

## Local setup

Requirements: Python 3.12 + `uv`, Node 24 LTS + `pnpm` (frontend slice), Docker
for the pinned local stack.

```bash
cp .env.example .env        # replace local-only placeholder credentials
docker compose up -d paradedb redis minio
./scripts/bootstrap-db.sh
uv --directory backend run alembic upgrade head
./scripts/check.sh
```

## Rules that are easy to get wrong

- Tenant identity comes only from the authenticated principal, never from a
  request body or task payload.
- Every tenant-scoped query runs in a transaction with
  `set_config('app.tenant_id', ..., true)` in the same transaction.
- Application traffic uses `rag_app` (non-superuser, non-owner, no BYPASSRLS);
  migrations use `rag_migrator`; provisioning uses `rag_provisioner`; no
  superuser in app/worker paths.
- Never log answer text, document content/excerpts, API keys, authorization
  headers, cookies, or query text by default.
- No secrets in repository files, evidence summaries, logs, or CI logs.
- No unverified claim (latency, recall, "near-zero hallucination") presented as
  measured fact; record unverified gates explicitly as failures/unverified.
- Extend tests for every new behavior; do not mark done from an agent summary
  without command output.
- Record independent review findings and their resolution in `docs/reviews/`.
