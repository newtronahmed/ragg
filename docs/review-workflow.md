# Development and Review Workflow

Status: Active.

Method: spec-driven development with evidence-based completion. The architecture
authority is `rag-verification/DECISIONS.md`; the current slice spec and task
list govern implementation.

## Roles

- **Implementer (main session):** executes one approved task at a time, writes
  tests, runs verification commands, records evidence, and fixes review
  findings.
- **Reviewer (`reviewer` subagent, model `commandcode/z-ai/glm-5.3-flash#high`):**
  read-only independent review of the task implementation against its spec,
  acceptance criteria, and security/tenant-isolation decisions. Configured in
  `.opencode/agents/reviewer.md`. It cannot edit files or run shell commands.
- **Human reviewer:** approves specs, plans, task lists, and phase checkpoints.

## Task loop

1. Confirm the task is approved and its dependencies are complete.
2. Work on a short-lived branch off the default branch; use Conventional Commits;
   commit a failing test before the fix where practical.
3. Implement only that task's approved scope. If the contract must change, stop
   and update the spec for human approval before code.
4. Run the task's verification commands (`./scripts/check.sh` plus slice
   integration/gate commands) and capture real output.
5. Launch the `reviewer` subagent with:
   - task ID/title and acceptance criteria,
   - files changed,
   - relevant spec and decision sections,
   - verification command output (redact secrets).
6. Fix every blocking and important finding; rerun the verification commands.
7. Re-run the reviewer until no blocking/important findings remain.
8. Record the review in `docs/reviews/<slice-or-feature>.md` using
   `docs/reviews/TEMPLATE.md` (verdict, findings, resolution, evidence).
9. Update the task checkbox/evidence only when command output proves completion,
   then open/update a PR using `.github/pull_request_template.md`.
10. Stop at each phase checkpoint for human/CODEOWNER review.

## Pull request flow

- PR description links spec/task acceptance IDs, lists verification evidence,
  says whether the spec/decision record changed, and links the review record.
- `.github/CODEOWNERS` requires human review for specs, decisions, `.github/`,
  bootstrap script, and migrations.
- `rag-verification/` historical evidence remains frozen; decisions amendments
  are recorded with evidence/approval.
- See `CONTRIBUTING.md` and `.github/pull_request_template.md` for the exact
  checklist (adapted from the owner's existing repository PR conventions).

## Evidence rules

- No completion claim without command output; agent summaries are not evidence.
- Test failures, missing Docker, or unverified pins are recorded as failures or
  unverified evidence, never silently skipped or reported green.
- Evidence summaries under `evidence/` contain commit hash (when available),
  command/result rows, timestamps, and pinned image digests; no secrets or
  environment values. Raw CI logs remain CI artifacts.
- Do not modify `rag-verification/` historical files. New project tests live in
  the new test tree.

## Repository connection note

The local repository may have no remote connected. The workflow is local-first:
review uses changed working-tree files and git diff if available; do not push,
open pull requests, or send external messages without explicit human approval.
If the repository has an origin remote, remove embedded credentials from its
URL and rotate any exposed token before pushing.
