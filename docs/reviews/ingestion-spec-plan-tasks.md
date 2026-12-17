# Review: Ingestion spec, plan, and tasks (PR #7)

- Date: 2026-12-17
- Branch: `ingestion/spec-plan-tasks`
- Scope: `specs/02-ingestion-slice.md`, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-tasks.md` (docs-only gate before implementation)
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no blocking findings remain

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Blocking | Task 01/02 | Circular dependency: Task 01 required GLiNER packages "verified in Task 02" while Task 02 depended on Task 01 | Task 01 adds known deps only (incl. `psycopg[binary]`); Task 02 runs candidate GLiNER ONNX packages via temporary `uv run --with` and pins verified packages into `pyproject.toml`/`uv.lock` within Task 02 |
| Blocking | Task 01 | `psycopg` missing from deps despite sync DB URL | Added `psycopg[binary]` to Task 01/plan T1 |
| Important | Plan worker flow, Tasks 12/14A/21B | DELETE-vs-replacement race could resurrect chunks for a `deleting` document | Final replacement transaction now re-reads document and refuses/rolls back on `deleting`/attempt ownership change; unit + integration tests required |
| Important | Task 11/21A, plan checkpoint | No sync pooled-connection tenant-context reuse test | Added explicit real-DB sync pool-reuse acceptance in Task 21A and Task 11 note; checkpoint updated |
| Important | Plan/Task 13/25, spec §7.1 | Sweeper had no scheduling mechanism | Added `DELETE_SWEEP_INTERVAL_SECONDS`, Celery `beat_schedule` in Task 13, runbook beat/manual trigger in Task 25, spec periodic sweeper wording |
| Important | Plan graph, Task 14/15 | Dependency graph had T14 -> T15 while Task 14 needed T15/18 helpers | Graph and dependencies updated to T13 -> T15 -> T14A/T14B with T18 helpers as integration points |
| Important | Tasks 14/21/23 | M/L and L sizes violated XS/S/M taxonomy; oversized tasks | Split Task 14 into 14A/14B, Task 21 into 21A/21B, Task 23 into 23A/23B; all scopes now XS/S/M; Task 19 selector mappings updated |
| Important (re-review) | Task 19, Tasks 21A/23A | Selectors mapped to future split-sibling files, breaking first-consuming verification commands | Selectors now use `-k` module-stem filters over `tests/integration` (or runtime existing-file filtering) so commands pass before later siblings land; Task 19 deps add Task 11 |
| Minor | Task 25 | YAML check relied on missing PyYAML | Uses `uv --directory backend run --with pyyaml` |
| Minor | Spec §3 vs plan | Corrupt retry wording mismatch | Spec clarifies corrupt/unreadable/unsupported/scanned are permanent failures (no retry); transient infra errors retried |
| Minor | Task 15/16/24 | Upload/delete request counters asserted but not assigned | Task 16 acceptance requires bounded request/status metric increments |
| Minor | Plan/spec/Tasks 12/25 | Reprocess CLI mentioned but not built | Clarified internal service-only path; no public endpoint or CLI wrapper this slice |
| Minor | Task 04 | Fixture path fragility from backend cwd | Unit test resolves repo root programmatically |
| Minor | Task 13, plan | Celery concurrency/ONNX threads missing | `WORKER_CONCURRENCY=2` start, `WORKER_ONNX_THREADS=1` added |
| Minor | Task 25 | Status transitions counter mapping to DECISIONS §13.3 unclear | Runbook notes transitions counter approximates status counts (not gauge) |
| Minor | Task 10 | Owner RLS policy scope/verification | SELECT-only policies mirroring 0002; integration test proves `rag_app` gains no cross-tenant read capability |
| Minor | Task 07 | Stale integration task reference | Updated to 21A/23A |
| Minor | Spec structure / Task 02 | Structure sketch missed maintenance/sync/transitions/worker_metrics; Task 02 verification omitted `--with` note | Structure updated; Task 02 verification notes temporary candidate package specs recorded in evidence |
| Minor | Plan graph T16 | Annotation referenced Task 12 instead of Task 11 helper dependency | Graph aligned to Task 11/18 helpers |

## Verification evidence

- Docs consistency checks for all three spec files: no secret/content/production
  data; acceptance criteria/verification/dependencies/files/sizes present for
  all tasks; only XS/S/M scope labels remain; cross-references checked.
- Existing architecture decisions (four resolved decisions, deferred scope, no
  `rag-verification/` edits) confirmed intact by independent review.
- Implementation has not started; Tasks 01–26 pending human approval.

## Follow-ups

- Human / CODEOWNER decides whether to approve plan/tasks and proceed to
  ingestion Task 01.
