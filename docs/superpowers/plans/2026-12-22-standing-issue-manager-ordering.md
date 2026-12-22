# Standing Issue Manager Ordering Plan

## Goal

Serialize standing-issue manager executions and prevent the same selected issue
from being dispatched ahead of an earlier selection. The workflow already has
the required non-canceling concurrency group, so no workflow concurrency change
is needed. Before dispatching each eligible issue, move its canonical project
item to the end of the backlog, verify that mutation, and only then dispatch
it.

## Scope and files

- **Change:** `.opencode/agent/standing-issue-manager.md`
- **Do not change:** `.github/workflows/standing-issue-manager.yml`; its
  workflow-level `concurrency.group: standing-issue-project-manager` and
  `cancel-in-progress: false` already serialize scheduled and manually started
  runs. Do not add job-level or duplicate concurrency.
- **Reference only:** `scripts/gh_cli_wrapper.py:168-191` is the repository's
  guarded project-v2 GraphQL path, including
  `updateProjectV2ItemPosition`. No wrapper implementation change is required.

## Implementation steps

1. Update the standing manager's command policy to keep `gh project` and REST
   as the default, while allowing the narrow repository-approved exception:
   use the guarded `gh api graphql` project-v2 query/mutation path only to read
   the complete ordered item sequence and to call
   `updateProjectV2ItemPosition`. Continue rejecting unrelated direct
   GraphQL operations.
2. Make the per-issue dispatch sequence explicit. For each selected eligible
   issue, before `gh workflow run`:
   - Re-read the project item and verify its canonical content repository,
     issue/content ID, and absolute URL match the selected issue. Fail closed
     on a missing or mismatched identity.
   - Read the ordered project items and identify the current final item. If
     the selected item is already last, treat the ordering step as successful.
     Otherwise call the approved guarded
     `updateProjectV2ItemPosition` mutation with the selected item and the
     current last item as `afterId` (moving it to the end).
   - Re-read the project state and verify the selected canonical item is now
     last and still identifies the same issue. If the mutation or verification
     fails, print the reason and do not dispatch that issue; continue safely
     with the remaining selection rules.
   - Dispatch only after successful ordering verification. If dispatch later
     fails, leave the item at the end and report the dispatch failure; do not
     attempt an unrequested rollback.
3. Preserve the existing stale-label cleanup, eligibility/deduplication,
   dispatch cap, absolute `-R` command forms, and untrusted-content handling.
   Keep output concise but include whether an item was already last, moved and
   verified, skipped for identity/order failure, or moved before a failed
   dispatch.

## Approaches considered

- **Duplicate workflow/job concurrency:** rejected; the workflow already
  serializes the full manager execution and duplicate declarations add no
  protection while increasing configuration drift.
- **Add a script/helper or broaden the wrapper:** rejected; the behavior is
  prompt-driven and the wrapper already guards the required mutation. Extra
  code would duplicate policy and expand the GraphQL surface.
- **Recommended — narrow agent-policy change using the guarded path:** keeps
  the smallest complete diff, preserves the existing manager architecture, and
  makes ordering fail closed immediately before each dispatch. It also handles
  the already-last and dispatch-failure cases without losing the ordering
  guarantee.

## Verification

- Run `./scripts/completion-check` from the repository root after
  implementation; do not add a test that only asserts prompt text.
- Because the changed behavior source is a manager agent, manually dispatch
  both `https://github.com/bacluc-agent-org/agent-runner/actions/workflows/kanban-manager.yml`
  and
  `https://github.com/bacluc-agent-org/agent-runner/actions/workflows/standing-issue-manager.yml`
  on the final implementation branch, wait for terminal results, and verify
  configured project numbers and non-skipped manager jobs. Record absolute
  job/step links as required by `AGENTS.md`.
- Do not count automatic `ci.yml` as agent-owned testing. Live manager
  verification depends on configured project access and may need to be run
  after implementation; do not claim it here as already performed.

## Risks and assumptions

- Project-v2 item pagination must be handled when determining the true final
  item; a truncated list could move an issue to the wrong position.
- A project can change between the pre-mutation read and the verification
  read. The post-mutation canonical identity and final-position check is the
  fail-closed guard; a mismatch must prevent dispatch.
- Moving before dispatch is intentionally not rolled back if workflow dispatch
  fails, so the next run can retry from the end without falsely claiming the
  issue was not considered.
- The existing workflow-level concurrency is assumed to remain the sole
  serialization mechanism for standing-manager runs.
