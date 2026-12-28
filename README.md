# agent-runner

This repository runs an automated software agent that turns ideas into merged
pull requests. You write an idea as a GitHub issue, and the agent implements
it and replies to follow-up comments on the issue. A branch and pull request
follow when the work changes code; a no-code-change task delivers its result
on the issue instead.

## How it works: two repositories

The system is split across two public repositories:

- [`bacluc-agent/agent-todo`](https://github.com/bacluc-agent/agent-todo) —
  the "idea box". All issues live here.
- [`bacluc-agent-org/agent-runner`](https://github.com/bacluc-agent-org/agent-runner) —
  the "workshop". This repository contains the GitHub Actions workflows that
  run the agent.

There are some example issues in [issues](../../issues) that show how the issues could look like. \
The runner reads issues from the todo repository through the
`ISSUE_REPOSITORY` repository variable (set to `bacluc-agent/agent-todo`).

The workflows were moved here from `agent-todo` in
[PR #170](https://github.com/bacluc-agent/agent-todo/pull/170)
([issue #42](https://github.com/bacluc-agent/agent-todo/issues/42)).

## How an idea becomes an implementation

Everything runs on a schedule in GitHub Actions. No human has to start
anything.

1. **An idea becomes an issue.** Anyone writes an idea as an issue in
   `agent-todo`. It does not need a special format.
2. **The issue is refined** (every 4 hours at :07). The _issue-refiner_ agent
   rewrites the issue body into two clear sections — `## Goal` and
   `## How to implement` — and labels it `ready-for-implementation`.
3. **An issue is dispatched** (hourly). The `kanban-manager` and
   `standing-issue-manager` workflows pick ready issues from the configured
   organization projects and start the implementation.
4. **The issue is implemented** (right after dispatch). The _coordinator_
   agent checks which AI models are currently available (using a cache so it
   stays fast), picks a model, and implements the issue. It keeps a single
   structured progress comment on the issue. When the work changes code, the
   coordinator pushes the work to its own branch; the workflow pushes
   `agent-run/<issue-number>-<run-id>` only as a fallback for uncommitted work.

   Standing dispatches claim the issue with `agent-running` for the run too, so the
   project manager does not start a second run for the same issue, and the runner
   injects the issue's open pull requests into the prompt so an existing branch is
   reused instead of a duplicate pull request.

   The plain claim blocks all dispatches; a run-scoped claim blocks dispatch while
   that run is queued or in progress. Pending progress rows have the same blocking
   behavior, and stale claims and pending rows are cleaned up only after the
   associated run is verified terminal.

   The runner updates the canonical progress comment before claiming the issue and
   finishes that same comment without creating status comments. It validates open
   PR matches itself, reuses only one unambiguous branch in an allowed repository
   or its `bacluc-agent` fork, and safely falls back to a generated run branch
   when matches are ambiguous or lookup fails. An existing open PR can therefore
   be updated or reused instead of opening a duplicate.

5. **A pull request is opened, when code changed.** The coordinator agent opens
   the pull request itself. Its description links the GitHub Actions runs that
   prove the change works.
6. **A human merges.** A person reviews the pull request and merges it. Every
   push and pull request is checked by the CI workflow first.

```text
idea (issue in agent-todo)
  → refine (every 4 hours at :07)
  → dispatch (project managers, hourly)
  → implement (coordinator agent)
  → pull request (opened by the agent, when code changed)
  → merge (human)
```

## The parts

### Workflows (the schedule)

| Workflow                       | When it runs                                | What it does                                                                                                                                                                                            |
| ------------------------------ | ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ci.yml`                       | every push to `main` and every pull request | Quality gate: runs the completion check (formatting, workflow lint, tests). Nothing merges if this fails.                                                                                               |
| `refine-issues.yml`            | every 4 hours at :07                        | Rewrites vague issues into `## Goal` + `## How to implement` and labels them `ready-for-implementation`.                                                                                                |
| `kanban-manager.yml`           | hourly at minute 32                         | Dispatches ready issues from the configured Kanban project to the implementation workflow.                                                                                                              |
| `standing-issue-manager.yml`   | hourly at minute 42                         | Dispatches ready standing issues from the configured project to the implementation workflow.                                                                                                            |
| `opencode.yml`                 | called by the other workflows               | The core runner: checks model availability, selects a model, runs the coordinator agent, pushes the work, keeps one structured progress comment on the issue, and only short replies to human comments. |
| `refresh-chatgpt-auth.yml`     | 1st and 15th of each month                  | Keeps the OpenAI login working by refreshing the OAuth token (browser login as fallback).                                                                                                               |
| `invite-owner.yml`             | daily at minute 23 after 04:00 UTC          | Invites the `FORK_INVITE_USER` GitHub user with `push` permission to every `bacluc-agent` repository that does not already have them as collaborator.                                                   |
| `renew-interaction-limits.yml` | 1st of each month                           | Renews the repository interaction limit so collaborators can keep working.                                                                                                                              |

### Actions (reusable building blocks)

- `setup-opencode` — installs the OpenCode CLI, copies shared agent
  configuration from `bacluc/provision-machines`, seeds stored ChatGPT OAuth
  tokens, refreshes them on demand through a per-job OpenAI OAuth proxy, and
  routes OpenAI requests through that proxy.
- `model-availability` — probes which AI models currently work and stores the
  result in a cache issue in the todo repository. It discovers ChatGPT/Codex
  models with the standalone OAuth bearer token and probes them through OpenAI OAuth proxy.
  Probing every model on every run would be slow and expensive; the cache makes
  it cheap.

`opencode.yml` and `refine-issues.yml` prefer models outside the shared
`scripts/model-deny-list.txt` and filter that list out of every automatic
choice, even the last resort; the selected model is still validated before
dispatching.

### Agents (the AI personas)

- `issue-refiner` — a technical writer that rewrites issue bodies into
  `## Goal` and `## How to implement`, keeping at most 4000 visible
  characters before any `<details>` fold and moving the rest into one
  `<details><summary>Extra context</summary>` fold inside the
  implementation section.
- `coordinator` and `model-discovery` — the main implementer and the model
  picker. They live in `bacluc/provision-machines` and are installed by the
  `setup-opencode` action.

### Scripts

- `completion-check` — runs all quality checks (see below).
- `validate_refined_issue.py` — checks that a refined issue body has exactly
  the two required sections and at most 4000 visible characters before any
  `<details>` fold (reason `too_long`); extra detail goes into a
  `<details>` fold inside the implementation section.
- `dump_subagent_transcripts.py` — dumps agent session transcripts for
  debugging.
- `refresh-token.py` / `chatgpt-login.py` — refresh the ChatGPT OAuth bearer
  token without OpenCode, or fall back to a browser login.

## GitHub CLI wrapper

`setup-opencode` installs a Python-stdlib `gh` wrapper in
`$RUNNER_TEMP/gh-cli-wrapper` before starting OpenCode. `GITHUB_PATH` makes it
apply to subsequent steps and child shells, including work in other checkouts.
The installer saves the real CLI's absolute path before changing PATH.

- `gh pr create` and `gh pr new` require exactly one explicit `-R`/`--repo`
  targeting `BacLuc`, `bacluc-agent` or `bacluc-agent-org` (case-insensitive)
  on github.com. For outsider repositories, create the fork and a branch
  representing upstream main, then open the PR with `-R bacluc-agent/<repo>`
  against that branch.
- `gh pr revert` requires exactly one PR number or github.com PR URL and an
  explicit `-R`/`--repo` (or a URL selector) targeting `BacLuc`,
  `bacluc-agent` or `bacluc-agent-org`; implicit destinations fail closed. The
  REST revert endpoint `repos/OWNER/REPO/pulls/N/reverts` is checked the same
  way.
- REST PR creation is checked too, including implicit POST via fields or
  `--input`. Ambiguous options, noncanonical paths and routing overrides fail
  closed. Ordinary REST reads, issue comments, PATCH, forks and dispatches remain
  available; accepted calls preserve arguments, stdin, output and exit status.
- `gh api graphql` is allowed only for project-v2 queries using the supported
  fields and operations (`ProjectV2`, `projectV2Items`,
  `updateProjectV2ItemFieldValue`, `updateProjectV2ItemPosition`, ...); any
  other `gh api graphql` is denied. Configured alias execution, alias
  management and extension commands are denied. Use builtin CLI commands or
  canonical REST endpoints instead. Unknown builtin commands/options on guarded
  routes require review before adding support; this is not a complete CLI parser.

This is an accidental-misrouting guardrail, **not a sandbox or universal PR
prevention**. An absolute executable path, direct HTTP, changing PATH or changing
the wrapper can bypass it. CLI builtin commands may internally use GraphQL;
only direct `gh api graphql` is denied.

Read-only `gh` calls can be served from a shared cache to reduce GitHub API
traffic. The wrapper caches only `api` GET/HEAD reads (no body/`--input` and no
GraphQL), `issue|pr|run|repo view|list`, and `search <subcommand>` results. Cache
entries are JSON records (`stdout`, `returncode`, `cached_at`, `ttl_seconds`) in
`$RUNNER_TEMP/gh-cli-cache/snapshot.json`. The setup action restores this
directory from the GitHub Actions cache using the `gh-cli-cache-${runner.os}-`
restore prefix. Each run saves its finalized snapshot under the immutable key
`gh-cli-cache-${runner.os}-${github.run_id}-${github.run_attempt}`; the cache is
not stored in an issue and has no GitHub issue-body size limit. Reads use the
local snapshot independently of issue-tracking configuration.
`GH_CACHE_TTL_SECONDS` sets the TTL (default 86400 seconds). Expired entries are
refreshed on the next read; when a refresh fails, a stale entry is served
instead of failing the command.

Issue/PR body updates can seed a known resource body and invalidate related lists.
Comment edits can seed the known comment entry and invalidate related comment lists.
Comment creation only invalidates related comment lists because there is no
comment ID available to seed. Mutations, `auth` commands, GraphQL, stdin-backed
body/input (`-`), and commands denied by the wrapper are never cached and are
never served from cache.

Successful mutations append a record to
`$RUNNER_TEMP/gh-cli-cache/mutations.jsonl`. Before the Actions cache is saved,
finalization purges each affected resource and its related lists or comments
from `snapshot.json`, then clears the journal.
Mutation-capable workflows save the finalized snapshot with `if: always()`.
Malformed snapshots are ignored and local cache I/O is best effort, leaving the
real `gh` result unchanged when caching cannot be used.

Regression tests use a fake backend and never create forbidden PRs. Run
`./scripts/completion-check` for all repository checks. The dispatchable CI
workflow also runs the actual setup composite with a fake backend and verifies
forwarding and historical denial in a later step outside the checkout.

## Repository variables

Set these in Settings → Secrets and variables → Actions → Variables:

| Variable                         | Description                                                                                                                                | Default                             |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------- |
| `ISSUE_REPOSITORY`               | Repository for issue tracking (format: `owner/repo`)                                                                                       | `github.repository`                 |
| `MODEL_AVAILABILITY_CACHE_ISSUE` | Issue number used as the model-availability cache                                                                                          | auto-detected                       |
| `FORK_INVITE_USER`               | GitHub user invited with `push` on every new fork (exposed to the `github-fork-invite` skill as `GITHUB_FORK_INVITE_USER`; empty disables) | unset (skill no-op)                 |
| `PROJECT_OWNER`                  | GitHub account (organization or user) that owns the organization projects managed by the Kanban and standing-issue managers                | `github.repository_owner`           |
| `KANBAN_PROJECT_NUMBER`          | Organization project number for the implementation Kanban manager                                                                          | unset (Kanban manager skips work)   |
| `STANDING_PROJECT_NUMBER`        | Organization project number for the standing-issues manager                                                                                | unset (standing manager skips work) |
| `MAX_AGENT_DISPATCHES`           | Maximum new coordinator dispatches per project-manager run                                                                                 | `5`                                 |

### Project manager configuration

The `kanban-manager` and `standing-issue-manager` workflows run hourly and can
also be started manually. Set `KANBAN_PROJECT_NUMBER` and
`STANDING_PROJECT_NUMBER` to the pre-provisioned organization project numbers,
and set `PROJECT_OWNER` to the account that owns them (defaults to
`github.repository_owner`). Set `MAX_AGENT_DISPATCHES` to cap each run (the
default is 5). The workflows use `BACLUC_AGENT_GITHUB_TOKEN`,
which must be allowed to read and edit organization projects as well as issues,
pull requests, and workflow dispatches.

## Secrets

Secrets are stored in Settings → Secrets and variables → Actions → Secrets.
Never print their values.

| Group                           | Secret                                                                     | Used for                                                                       |
| ------------------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| GitHub access                   | `BACLUC_AGENT_GITHUB_TOKEN`                                                | All issue, PR, and workflow operations                                         |
| GitHub access                   | `FORK_INVITE_USER`                                                         | Fallback for the `FORK_INVITE_USER` variable (variable wins when both are set) |
| AI providers                    | `OPENCODE_GO_API_KEY`, `OPENCODE_GO_2_API_KEY`, `OPENROUTER_API_KEY`       | API keys for the AI model providers                                            |
| ChatGPT OAuth                   | `CHATGPT_ACCESS_TOKEN`, `CHATGPT_REFRESH_TOKEN`                            | Independent bearer and rotating refresh tokens, updated by agent workflows     |
| ChatGPT OAuth                   | `OPENAI_OAUTH_CLIENT_ID`                                                   | Optional client-ID override; defaults to the OpenCode public client ID         |
| Web search                      | `BRAVE_API_KEY`                                                            | API key for the `brave-search` MCP server (optional)                           |
| OpenAI login (ChatGPT fallback) | `CHATGPT_EMAIL`, `CHATGPT_PASSWORD`, `CHATGPT_2FA_KEY`, `CHATGPT_TOTP_KEY` | Browser login fallback with a ChatGPT account                                  |
| OpenAI login (OpenAI fallback)  | `OPENAI_USERNAME`, `OPENAI_PASSWORD`, `OPENAI_2FA_KEY`                     | Browser login fallback with an OpenAI account                                  |

## Completion check

Run `./scripts/completion-check` before pushing. It runs all quality checks
in Docker and exits non-zero if any check fails:

- Prettier formatting check (`prettier --check .`)
- actionlint (workflow syntax)
- TypeScript type check (`npx tsc --noEmit`)
- OpenCode plugin tests (`node --test`)
- pytest (script tests)

`.github/workflows/ci.yml` runs the same script on every push to `main` and
every pull request.

## Examples: from idea to merged change

The examples below are text excerpts rendered from the real issue, pull
request, and change. They show how an idea becomes an implementation.

### Example 1: in this repository

Issue [bacluc-agent/agent-todo#184](https://github.com/bacluc-agent/agent-todo/issues/184)
→ pull request [bacluc-agent/agent-runner#9](https://github.com/bacluc-agent/agent-runner/pull/9).

**The issue** (excerpt):

```text
## Model-availability check too slow (16–25 min) & cache not updated & OpenRouter not chosen

**Reporter:** coordinator run 34649959505 (model `opencode/big-pickle`), 2026-09-11 21:33–21:59Z.

### Symptoms
1. **`Check model availability` step takes ~16–25 min on every run.** Observed: run 34649959505
   spent 25 min in the model-availability step alone; the whole run was 26 min.
2. **Cache is not updated between runs.** ... the 21:33 run never wrote a fresh cache back
   despite probing for 25 min. Next run therefore re-probes everything again.
3. **OpenRouter models are never chosen.** ... never appear in the model-availability cache
   (0 openrouter entries) and are not in the coordinator's fallback/selection candidate list.

### Desired behavior
- Non-refresh runs must be fast: if the cache has a fresh `ok` entry (within TTL), skip the probe.
- Only when entries are actually stale should a full refresh run take the ~16 min.
- OpenRouter free models should be eligible for selection.

### To do
- [ ] Investigate why `write_cache` fails / cache is not persisted after a successful probe run.
- [ ] Investigate why probes mostly end up `ok:false` (timeout/auth/balance?) ...
- [ ] Make selection include `openrouter` candidates ...
- [ ] Do not probe all models on every run ... the availability check runs in 5 min.
```

**The pull request description** (excerpt):

```text
## Root cause
The model-availability probe had five compounding problems:
1. **Cache never persisted** — the cache was written to a repo path that didn't survive
   between runs, so every workflow run re-probed all models, taking the full 16–25 minutes.
2. **Cache body exceeded the 64KB issue limit** — ... writes failed.
3. **OpenRouter never selected** — the select-model fallback didn't include OpenRouter ...
4. **Unbounded probing** — every stale candidate was probed on every run ... → 16–30 min.
5. **Probes dominated by doomed candidates** — ~68% of probes failed with `Insufficient credits`
   on OpenRouter **paid** models ...

## Proof: step under 5 min
| Run | Cache state | 'Check model availability' duration |
|---|---|---|
| 34665350884 | worst case (all 280 entries aged stale) | **2 min 52 s** |
| 34666623043 | common case (275/280 fresh) | **48 s** |
| 34678823585 | fresh cache (final head, post-fix) | **12 s** |

Contrast — old code (main): hourly run 34665106771 took **29 min 38 s** in the same step.

## Tests
`uv run --group dev pytest -q` → **336 passed**. `./scripts/completion-check` → green.
```

**The change** (excerpt, 6 files, +560/−41):

```diff
 AVAILABLE_TTL_HOURS = 24
-FAILED_TTL_HOURS = 2
+FAILED_TTL_HOURS = 24
 FREE_PATTERNS = [r"(?:-|:)free$", r"big-pickle"]
 PROVIDER_WHITELISTS: dict[str, list[str]] = {
-    "openrouter": [r"(?:-|:)free$", r"big-pickle", r"glm", r"gpt-5\.6-luna", r"qwen", r"kimi"],
+    "openrouter": [r"(?:-|:)free$", r"big-pickle"],
+    "opencode": [r"(?:-|:)free$", r"big-pickle", r"glm", r"gpt-5\.6-luna", r"qwen", r"kimi"],
 }
 MAX_CONCURRENT = 5
-PROBE_TIMEOUT_SECONDS = 60
+PROBE_TIMEOUT_SECONDS = 30
+PROBE_BUDGET = 30
```

The PR description links the GitHub Actions runs that prove the change works — this is the convention required by `AGENTS.md` in this repository. The change reduced the model-availability check from ~16–25 min to under 5 min (and often under 1 min) by fixing cache persistence, adding a probe budget, and including OpenRouter free models in selection.

### Example 2: in a remote repository

This example was solved by the agent running in this repository, working in
the `ecamp/ecamp3` repository. The idea came from an ecamp3 issue, was tracked
in `bacluc-agent/agent-todo`, and the pull request was merged into ecamp3.

Issue [bacluc-agent/agent-todo#152](https://github.com/bacluc-agent/agent-todo/issues/152)
→ pull request [ecamp/ecamp3#10722](https://github.com/ecamp/ecamp3/pull/10722).
ecamp3 is a camp management web app for Swiss youth organizations; the idea
came from [ecamp/ecamp3#10046](https://github.com/ecamp/ecamp3/issues/10046).

**The issue** (excerpt):

```text
## Goal
In the camp admin checklist UI, guests and outsiders must be read-only: the
checklist rename button, item drag-and-drop, and item edit controls must be
hidden/disabled for non-contributors, while members and managers retain full
editing.
```

**The pull request description** (excerpt):

```text
Fixes #10046

## Problem
In the camp admin, guests could still edit checklists: rename them, drag-drop
items, and edit item content. The UI gated editability on `isOutsider` alone,
but a guest has `isOutsider = false` (they have a role — just the wrong one).
Only users with *no* role at all are outsiders.

## Fix
In `frontend/src/components/checklist/ChecklistDetail.vue`, gate editability on
a new `isReadOnly` computed (`isGuest || isOutsider`) instead of `isOutsider`:

- Rename pencil button: `!isOutsider` → `!isReadOnly`
- `debouncedDisabled` (drives drag-drop and item editing via the `disabled`
  prop on `SortableChecklist`/`SortableChecklistItem`): `isOutsider` → `isReadOnly`

Using `isGuest || isOutsider` rather than `!isContributor` preserves editing in
the global admin (`/admin/checklists`), where `camp` is null and all role flags
are false.

## Verification
- `npm run lint:check` passes
- `npm run test:unit` passes (1268 tests, 0 failures)
- Verified `SortableChecklist.vue`/`SortableChecklistItem.vue` honor the
  `disabled` prop (read-only rendering, hidden add/edit controls);
  `ChecklistOverview.vue` already gates on `isContributor`

Tracked in bacluc-agent/agent-todo#152.
```

**The change** (excerpt, 1 file, +5/−2):

```diff
--- a/frontend/src/components/checklist/ChecklistDetail.vue
+++ b/frontend/src/components/checklist/ChecklistDetail.vue
@@ -10,7 +10,7 @@
      <v-toolbar-title v-if="!editChecklistName" tag="h1" class="font-weight-bold ml-0">
        {{ checklist.name }}
        <v-btn
-          v-if="!editChecklistName && !isOutsider"
+          v-if="!editChecklistName && !isReadOnly"
          icon
          class="ml-1 visible-on-hover"
          width="24"
@@ -116,6 +116,9 @@ export default {
    items() {
      return this.checklist.checklistItems().items.filter((item) => !item.parent)
    },
+    isReadOnly() {
+      return this.isGuest || this.isOutsider
+    },
  },
  async mounted() {
    await this.api
@@ -127,7 +130,7 @@ export default {
      .$loadItems()

    await nextTick()
-    this.debouncedDisabled = this.isOutsider
+    this.debouncedDisabled = this.isReadOnly
  },
  methods: {
    checklistRoute,
```

## FAQ

- **Why two repositories?** The main reason is security: you can't restrict
  what other people can post in your issues (you can set an interaction limit,
  but that is not enough). The issues (the "what") are separated from the
  machinery (the "how") so the todo repository stays readable and the runner
  can be reused.
- **Where does the AI configuration live?** In `bacluc/provision-machines`;
  the `setup-opencode` action installs it from the latest release tag.
- **How do I add an idea?** You don't — only `@BacLuc` does for this repository.
  You are free to fork this repository and point it to another issue repo.
  Open an issue in `bacluc-agent/agent-todo`. The refiner will turn it into a
  precise task.
- **How do I know what the agent is doing?** The agent keeps a single
  structured comment on the issue and updates it in place: management
  summary, design decisions, open pull request, verification evidence, and
  a table of action runs. It posts a new comment only as a short reply to
  a comment you wrote.
- **Who merges the pull request?** Mostly a human. In this repo, the agent
  already merged things by himself. The agent implements the change and opens
  the PR when the work changes code; a person reviews and merges.
