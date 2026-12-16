# Review: Foundation tasks 09-11

- Date: 2026-12-16
- Range: branch `foundation/tasks-09-11-schema`
- Spec: `specs/01-foundation-tasks.md` Tasks 09-11, `specs/01-foundation-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no remaining blocking findings

## Round 1 findings

| Severity | Location | Finding | Reference | Action |
| --- | --- | --- | --- | --- |
| Important | migration audit FKs / `tenancy.py` | Audit `tenant_id ON DELETE CASCADE` and `actor_key_id ON DELETE SET NULL` contradict append-only audit guarantee (cascade/update paths rejected by trigger or silent history loss if trigger disabled) | Task 09/11, DECISIONS §13.2 | Changed both audit FKs to `ON DELETE RESTRICT` in model and migration; added model test asserting RESTRICT |
| Important | migration grants | `rag_app` had whole-row `UPDATE` on `api_keys`, allowing un-revoking keys or changing hashes | DECISIONS §2.2 least privilege, Task 22 | Changed to `GRANT SELECT` + column-level `GRANT UPDATE (last_used_at)`; catalog evidence shows only `last_used_at` updatable; Task 22 acceptance extended with `has_column_privilege` assertion |
| Important | `evidence/foundation-tasks-09-11.md` | Evidence summarized catalog results without command/SQL transcript | Task 11 verification requirement | Committed verbatim catalog transcript at `evidence/foundation-tasks-09-11-catalog.txt` and updated evidence markdown to reference exact queries/results; recorded raw output for auto-attach, audit trigger rejection, RLS denial |
| Minor | migration FKs | Unnamed inline FKs drifted from model naming convention | maintainability | Named all FKs in migration to match SQLAlchemy naming convention |
| Minor | `document_chunks` | No index on `(tenant_id, document_id)` for reprocess/delete | ingestion query performance | Added `idx_document_chunks_tenant_document` to model + migration; child partition auto-creates matching btree index |
| Minor | `active_attempt_id` | No FK, possible dangling UUID | model clarity | Documented intentional circular relationship comment in model + migration |
| Minor | `env.py` | Offline mode required migration credentials unnecessarily | maintenance | Not changed in this slice; offline SQL generation already proven; candidate follow-up |
| Minor | `env.py` | Role guard hardcodes `rag_migrator` while bootstrap allows configured name | consistency | Kept fail-closed fixed role per spec boundary |
| Minor | tests | Status-check tests substring-based | test rigor | Kept; migration/model SQL consistency is verified by catalog and tests |

## Verification evidence

- `./scripts/check.sh`: ruff format/check OK; mypy 11 files OK; pytest 35 passed
- Fresh DB apply after review fixes: `alembic downgrade base`, `alembic upgrade head`, `alembic upgrade head`, `alembic current` -> `0001_foundation (head)`
- `evidence/foundation-tasks-09-11.md` and `evidence/foundation-tasks-09-11-catalog.txt` contain exact command/psql output:
  - all 7 tenant tables RLS enabled + forced; 7 policies using current_setting tenant context
  - audit triggers present; `UPDATE audit_events` rejected (`audit_events is append-only`)
  - unset tenant context insert denied (RLS violation)
  - `rag_app` column privileges on `api_keys`: only `last_used_at` updatable
  - audit FKs ON DELETE RESTRICT
  - parent BM25 index; rolled-back child partition creation auto-attached BM25 + btree child indexes
  - no default partition / 0 child partitions at rest

## Follow-ups

- FastAPI/CLI/provisioning integration tests arrive Tasks 12-23.
- Re-review after fixes is recorded separately if requested.
- Human/CODEOWNER review remains required for migration/RLS changes.
