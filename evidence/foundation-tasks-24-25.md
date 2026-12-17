# Foundation Tasks 24-25 evidence

- Date (UTC): 2026-12-17
- Branch: `foundation/tasks-24-25-gates-docs`

## Deliverables

- `scripts/run-gates.sh`: runs `./scripts/check.sh` and
  `./scripts/integration-tests.sh --slice foundation`, records exit/duration,
  validates ParadeDB digest shape and pinned image list, writes
  `evidence/YYYY-MM-DD-foundation-gates.md` with commit/pins/result rows and
  sanitized excerpts (`$ROOT_DIR` replaced with `<repo>`, credential patterns
  redacted), exits non-zero on any failure.
- `.github/workflows/ci.yml`: backend check job with uploaded log artifact;
  compose config job; Docker integration job invoking the same isolated script
  with uploaded log artifact; no production secrets.
- Runbooks: `docs/runbooks/bootstrap.md`, `provisioning.md`, `recovery.md`.
- README links to specs, runbooks, quickstart commands aligned with spec.

## Verification

```text
$ ./scripts/run-gates.sh --slice foundation
run-gates: wrote /Volumes/General /RAGG/evidence/2026-12-17-foundation-gates.md
exit 0

Results:
Supply-chain pins | compose.yaml digest extraction | n/a | n/a | PASS
Unit/lint/type | ./scripts/check.sh | 0 | 1 | PASS
Integration | ./scripts/integration-tests.sh --slice foundation | 0 | 87 | PASS
Overall: PASS
```

- Generated committed evidence: `evidence/2026-12-17-foundation-gates.md` (recorded code-fix commit `bf53bce`; evidence file itself added in follow-up commit `f8ea354`).
- `./scripts/check.sh`: ruff format/check OK, mypy 21 files OK, 70 unit tests passed.
- `./scripts/integration-tests.sh --slice foundation`: 16 integration tests passed.
- `.github/workflows/ci.yml` YAML parse OK (backend/compose/integration jobs).
- Runbooks scanned for corruption/secrets: clean; commands match bootstrap/provisioning/audit retention semantics and recovery stub status.
