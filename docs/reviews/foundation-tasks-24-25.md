# Review: Foundation tasks 24-25

- Date: 2026-12-17
- Range: branch `foundation/tasks-24-25-gates-docs`
- Spec: `specs/01-foundation-tasks.md` Tasks 24-25, `specs/01-foundation-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no blocking findings

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important | `scripts/run-gates.sh` | Missing/malformed ParadeDB digest or empty pinned images could still produce Overall PASS with `digest: unknown` | Added shape validation `^sha256:[0-9a-f]{64}$` and pinned-images presence check; failure sets Overall FAIL and adds Supply-chain pins row with `Pin verification:` header; reran gates -> all PASS/verified |
| Minor | `scripts/run-gates.sh` | Same-day reruns overwrite evidence file | Documented intentional latest-wins behavior in header comments |
| Minor | `scripts/run-gates.sh` | Local absolute path leaked into committed transcript excerpt | Sanitizer now rewrites `$ROOT_DIR` to `<repo>` |
| Minor | `.github/workflows/ci.yml` | `actions/upload-artifact@v4` behind current release | Updated to `actions/upload-artifact@v7.0.2` (verified latest GitHub release); YAML parsed |
| Minor | `README.md` | Quickstart `docker compose up --build -d` diverged from spec | Changed to `docker compose up -d paradedb redis minio` |
| Minor | specs `mypy backend/app` wording | `uv --directory backend` already changes cwd; literal spec command invalid | Updated plan/slice/tasks/project spec to `mypy app` (matching `scripts/check.sh`) |
| Note | `scripts/bootstrap-db.sh` | Theoretical mid-script psql failure could echo stdin \set text | No observed leak; documented local password constraint already; accepted as residual note |

## Verification evidence

- `./scripts/run-gates.sh --slice foundation` -> exit 0; generated `evidence/2026-12-17-foundation-gates.md` with timestamps, commit `bf53bce`, well-formed ParadeDB digest, all three pinned images, command/result table (Supply-chain pins PASS, Unit PASS, Integration PASS), sanitized output excerpts no secrets.
- `./scripts/check.sh`: ruff/mypy OK, 70 unit tests passed.
- `./scripts/integration-tests.sh --slice foundation`: 16 integration tests passed in gate run; transcript `evidence/foundation-tasks-18-23-transcript.txt`.
- `.github/workflows/ci.yml`: PyYAML parse OK; jobs backend/compose/integration; backend `./scripts/check.sh` + artifact log; integration `./scripts/integration-tests.sh --slice foundation` + artifact log; no production secrets referenced.
- Runbooks `bootstrap.md`, `provisioning.md`, `recovery.md` link exact commands/role boundaries/deprovision retention/audit RESTRICT/backup stub; README updated links and quickstart.

## PR #6 review note (2026-12-17)

- Replaced GNU-sed-only `/I` sanitizer with Python regex sanitizer in `scripts/run-gates.sh` so log redaction works identically on macOS BSD and Linux GNU environments.
- Re-ran `./scripts/run-gates.sh --slice foundation` after fix; evidence updated with new commit hash; no secrets in excerpts.

## Follow-ups

- Backup automation remains operations-owned stub for production readiness (documented).
- Next slices build ingestion/retrieval/generation/frontend on the foundation.
- Human/CODEOWNER review remains required for CI, scripts, runbooks, and gate evidence.
