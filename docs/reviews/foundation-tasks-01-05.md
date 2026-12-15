# Review: Foundation tasks 01-05 (Checkpoint 1)

- Date: 2026-12-15
- Range: foundation slice tasks 01-05 (pre-commit working tree)
- Spec: `specs/01-foundation-slice.md`, `specs/01-foundation-tasks.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
  (two rounds: initial review, re-review after fixes)
- Verdict: pass with no remaining blocking findings (one important review-record
  reference resolved by this file)

## Round 1 findings

| Severity | Location | Finding | Reference | Action |
| --- | --- | --- | --- | --- |
| Blocker | placeholder dirs | `.gitkeep` dirs appeared missing | Task 02 | Verified present; glob passed over hidden files; no file change needed except commands re-verified |
| Important | `scripts/spike-paradedb.sh` | Only `|||` operator tested, not `@@@` | Task 05 | Added both `@@@` and `|||` parent/direct-child queries and EXPLAIN; observed both return expected row |
| Important | `compose.yaml` | Third-party MinIO image chosen without recorded approval | Task 03 | Official image unavailability recorded; Elestio pinned digest approved by human 2026-12-15 in `evidence/foundation-stack-notes.md` |
| Important | `evidence/` | No verification evidence for Tasks 01-02 | Task 01-02 | Added `evidence/foundation-checkpoint1.md` with actual outputs; Docker-dependent runs later executed after approved restart |
| Minor | specs/plan | `pytest backend/tests/unit` invalid under `uv --directory backend` | Task 01 | Corrected to `pytest tests/unit` across specs/plan/tasks |
| Minor | `scripts/bootstrap-db.sh` | Passwords on psql argv; no `--help` | Task 04 | Passwords moved to stdin `\set`; added `--help` and unknown-arg exit 2; supported local charset documented |
| Minor | `compose.yaml` | MinIO console and bucket scope unclear | Task 03 | Loopback-only local comment added; bucket creation deferred and documented in slice spec |
| Minor | `scripts/spike-paradedb.sh` | Digest/version not emitted | Task 05 | Digest, PostgreSQL version and extension versions emitted; recorded in spike evidence |
| Minor | Task 12/19 | `REVOKE EXECUTE FROM PUBLIC` missing | Task 12 gate boundary | Added explicit requirement and assertion to Task 12/19 |

## Spike discovery and spec amendment

Task 05 spike on pinned `paradedb/paradedb:0.24.1-pg16` (PG 16.14, `pg_search`
0.24.1, `vector` 0.8.2) found that the BM25 index must be declared once on the
partitioned parent; ParadeDB auto-creates/attaches child BM25 indexes for
existing and future partitions. A manual second child BM25 index errors (`a
relation may only have one USING bm25 index`). Parent queries with both `|||` and
`@@@` prune to the target child and use the attached index. Specs,
`DECISIONS.md`, revised PRD and task list were amended before schema/provisioning
implementation.

## Round 2 re-review findings

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important | `evidence/foundation-checkpoint1.md` | Referenced review record file did not exist | Created this record |
| Minor | `evidence/foundation-stack-notes.md` | "Pending approval" wording stale | Updated to approved/dated |
| Minor | `compose.yaml` | Comment did not point to recorded approval | Pointer added |
| Minor | `scripts/bootstrap-db.sh` | `psql_quote` backslash/newline limitation undocumented | Support scope documented |

No blocking findings remain.

## Verification evidence

- `evidence/foundation-checkpoint1.md` — Task 01-05 commands and results
- `evidence/foundation-paradedb-spike.md` — spike detail and observed SQL behavior
- `evidence/foundation-stack-notes.md` — MinIO source approval and S3 notes
- `./scripts/check.sh` (added with contribution workflow) — backend lint/type/unit gate
- `./scripts/integration-tests.sh --slice foundation` — not yet implemented (later tasks in approved task list)

## Follow-ups / residual risks

- HNSW recall/index use was not demonstrated with one row per tenant; Gate 2
  owns exact-kNN recall measurement at realistic row counts.
- `docs/review-workflow.md` / PR workflow templates adapted from the owner's
  existing repository conventions; `.github/workflows/ci.yml` integration CI
  arrives with Task 25.
- Human/CODEOWNER review of this checkpoint remains required.
