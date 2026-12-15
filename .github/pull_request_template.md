## What and why

<One or two sentences.>

## Spec

- Spec / decision doc: `<path>`
- Task / acceptance IDs covered: `<Task NN / criterion>`
- Spec or decision record changed in this pull request: yes / no (must be yes if behavior changed)

## Evidence

- Verification commands and results:
  - `<command>` — `<result>`
- Evidence summary path (if applicable): `evidence/<file>.md`
- Unverified items / blockers (if any): `<explicit note or none>`

## Review

- Independent review record: `docs/reviews/<file>.md`
- Reviewer verdict: `<pass / pass with follow-ups / blocked>`
- Human / CODEOWNER review: `<required? names/status>`

## Checklist

- [ ] Failing test was committed/present before the fix where practical
- [ ] `./scripts/check.sh` passes (and slice integration gate passes where applicable)
- [ ] Independent review recorded in `docs/reviews/` with findings resolved
- [ ] Spec/task list updated first if the contract changed
- [ ] Migration/schema changes covered by tests and reviewed by CODEOWNER
- [ ] Tenant-isolation/RLS tests updated if a tenant table/query changed
- [ ] No secrets, credentials, answer text, document content, API keys, or auth headers in code/logs/evidence
- [ ] No historical `rag-verification/` evidence files modified
- [ ] Docs/runbooks updated if operations changed
