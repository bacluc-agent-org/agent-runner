# agent-runner

This repository runs an automated software agent that turns ideas into merged
pull requests. You write an idea as a GitHub issue, and the agent implements
it and reacts to review comments — all on its own. A branch and pull request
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
3. **An issue is selected** (hourly at :37). The _issue-selector_
   agent picks one ready issue, claims it with `agent-running` for the run, and
   writes the implementation prompt for the next step. The claim is removed
   when the run ends.
4. **The issue is implemented** (right after selection). The _coordinator_
   agent checks which AI models are currently available (using a cache so it
   stays fast), picks a model, and implements the issue. It keeps a single
   structured progress comment on the issue. When the work changes code, the
   coordinator pushes the work to its own branch; the workflow pushes
   `agent-run/<issue-number>-<run-id>` only as a fallback for uncommitted work.
5. **A pull request is opened, when code changed.** The coordinator agent opens
   the pull request itself. Its description links the GitHub Actions runs that
   prove the change works.
6. **Review comments are applied** (every 4 hours, at minute 32). The
   _review-fixes_ workflow finds open pull requests with review comments and
   sends the agent back to apply them.
7. **A human merges.** A person reviews the pull request and merges it. Every
   push and pull request is checked by the CI workflow first.

```text
idea (issue in agent-todo)
  → refine (every 4 hours at :07)
  → select (hourly at :37)
  → implement (coordinator agent)
  → pull request (opened by the agent, when code changed)
  → review comments → fixes (every 4 h)
  → merge (human)
```

## The parts

### Workflows (the schedule)

| Workflow                       | When it runs                                | What it does                                                                                                                                                                                            |
| ------------------------------ | ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ci.yml`                       | every push to `main` and every pull request | Quality gate: runs the completion check (formatting, workflow lint, tests). Nothing merges if this fails.                                                                                               |
| `refine-issues.yml`            | every 4 hours at :07                        | Rewrites vague issues into `## Goal` + `## How to implement` and labels them `ready-for-implementation`.                                                                                                |
| `hourly-issue.yml`             | hourly at :37                               | Picks one ready issue, claims it with `agent-running` for the run, and starts the implementation.                                                                                                       |
| `opencode.yml`                 | called by the other workflows               | The core runner: checks model availability, selects a model, runs the coordinator agent, pushes the work, keeps one structured progress comment on the issue, and only short replies to human comments. |
| `review-fixes.yml`             | every 4 hours at minute 32                  | Finds open pull requests with review comments and re-dispatches the agent to apply them.                                                                                                                |
| `refresh-chatgpt-auth.yml`     | 1st and 15th of each month                  | Keeps the OpenAI login working by refreshing the OAuth token (browser login as fallback).                                                                                                               |
| `renew-interaction-limits.yml` | 1st of each month                           | Renews the repository interaction limit so collaborators can keep working.                                                                                                                              |

### Actions (reusable building blocks)

- `setup-opencode` — installs the OpenCode CLI and copies the shared agent
  configuration from the `bacluc/provision-machines` repository (pinned to
  the latest release tag). The AI configuration lives there, not here.
- `model-availability` — probes which AI models currently work and stores the
  result in a cache issue in the todo repository. Probing every model on
  every run would be slow and expensive; the cache makes it cheap.

Selectors apply the shared `scripts/model-deny-list.txt` and stop instead of
dispatching when no allowed model is available.

### Agents (the AI personas)

- `issue-selector` — reads the candidate issues and picks one from the best
  available mechanically ranked tier.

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
- `refresh-token.py` / `chatgpt-login.py` — refresh the OpenAI login without
  a browser, or fall back to a browser login.
- `issue-selection-tail.txt` — the default selection instructions appended to
  the issue-selector prompt.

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
- Direct non-project-v2 `gh api graphql`, configured alias execution, alias management and
  extension commands are denied. Project-v2 GraphQL queries and mutations are limited to the
  supported project fields and operations; use builtin CLI commands or canonical REST endpoints
  for everything else. Unknown builtin commands/options on guarded routes require review before
  adding support; this is not a complete CLI parser.

This is an accidental-misrouting guardrail, **not a sandbox or universal PR
prevention**. An absolute executable path, direct HTTP, changing PATH or changing
the wrapper can bypass it. CLI builtin commands may internally use GraphQL;
only supported project-v2 GraphQL operations are allowed directly.

Regression tests use a fake backend and never create forbidden PRs. Run
`python3 -m unittest discover -s scripts -p test_gh_cli_wrapper.py` locally. The
dispatchable CI workflow also runs the actual setup composite with a fake backend
and verifies forwarding and historical denial in a later step outside the checkout.

## Repository variables

Set these in Settings → Secrets and variables → Actions → Variables:

| Variable                         | Description                                                                                                                                | Default                             |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------- |
| `ISSUE_REPOSITORY`               | Repository for issue tracking and cache (format: `owner/repo`)                                                                             | `github.repository`                 |
| `MODEL_AVAILABILITY_CACHE_ISSUE` | Issue number used as the model-availability cache                                                                                          | auto-detected                       |
| `FORK_INVITE_USER`               | GitHub user invited with `push` on every new fork (exposed to the `github-fork-invite` skill as `GITHUB_FORK_INVITE_USER`; empty disables) | unset (skill no-op)                 |
| `REVIEW_FIXES_OWNER`             | GitHub account (organization or user) whose authored pull requests the _review-fixes_ workflow searches for review comments                | `github.repository_owner`           |
| `KANBAN_PROJECT_NUMBER`          | Organization project number for the implementation Kanban manager                                                                          | unset (Kanban manager skips work)   |
| `STANDING_PROJECT_NUMBER`        | Organization project number for the standing-issues manager                                                                                | unset (standing manager skips work) |
| `MAX_AGENT_DISPATCHES`           | Maximum new coordinator dispatches per project-manager run                                                                                 | `5`                                 |

### Project manager configuration

The `kanban-manager` and `standing-issue-manager` workflows run hourly and can
also be started manually. Set `KANBAN_PROJECT_NUMBER` and
`STANDING_PROJECT_NUMBER` to the pre-provisioned organization project numbers
in `bacluc-agent-org`. Set `MAX_AGENT_DISPATCHES` to cap
each run (the default is 5). The workflows use `BACLUC_AGENT_GITHUB_TOKEN`,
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
| OpenAI login                    | `OPENCODE_AUTH_JSON`                                                       | The OpenAI OAuth credential (refreshed automatically)                          |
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
`uv run --group dev pytest -q` → **255 passed**. `./scripts/completion-check` → green.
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

### Standing research snapshots

These are dated, unedited snapshots of the source issues, not new work items.

#### Research tracker #76

[bacluc-agent/agent-todo#76](https://github.com/bacluc-agent/agent-todo/issues/76) remains **open and unedited**. The latest full synthesis is the 2026-12-07 comment [7474390474](https://github.com/bacluc-agent/agent-todo/issues/76#issuecomment-7474390474), and the later 2026-12-07 **no-delta** check is [7476823934](https://github.com/bacluc-agent/agent-todo/issues/76#issuecomment-7476823934). This subsection is a snapshot of that current state; the source issue was not edited.

#### Research-derived refined issue #227

The following is the complete refined body of [bacluc-agent/agent-todo#227](https://github.com/bacluc-agent/agent-todo/issues/227), explicitly derived from [#76](https://github.com/bacluc-agent/agent-todo/issues/76). Its standing mirror is [bacluc-agent-org/agent-runner-2#50](https://github.com/bacluc-agent-org/agent-runner-2/issues/50).

```text
## Goal

Add a runnable, stdlib-only bounded ReAct loop demo at `scripts/react_loop.py` in https://github.com/bacluc-agent-org/agent-runner that interleaves Thought → Action → Observation, hard-terminates at `max_steps`, parses actions with a regex against a dict-based tool registry, tracks token cost per step, and ships an assert-based self-check that fails if the loop exceeds the step cap or produces a trace without a tool call.

## How to implement

1. Create `scripts/react_loop.py` — plain Python 3.12, stdlib only, no new dependencies (`pyproject.toml` and its dev group stay untouched). Follow the repo's script conventions: module docstring at the top, `main()` guarded by `if __name__ == "__main__":`.

2. Implement the tool registry as a `dict[str, callable]`, e.g. `{"search": ..., "lookup": ...}`, with stub tool bodies that return fixed observation strings (e.g. `"search('weather') -> 'sunny'"`) so the demo runs fully offline with no API keys. An unknown tool name must not raise — the loop feeds an error observation back instead.

3. Implement the model as `fake_llm(prompt: str) -> str` returning scripted ReAct-formatted text following the format from https://arxiv.org/abs/2210.03629: `Thought: ...\nAction: tool[arg1, arg2]`. Script it deterministically based on the prompt content: (a) the first call returns one thought+action, (b) a call whose prompt contains the resulting observation returns an observation-driven second action, (c) a call whose prompt contains that second observation returns a final `Answer: ...` line. Also provide a never-answering variant that always returns `Thought: ...\nAction: ...` (no `Answer:`), used to exercise the step cap.

4. Write the action parser as one `re.search(r"Action:\s*(\w+)\[(.*?)\]", text)` plus a split on `,` for args. If the regex does not match or the tool name is not in the registry, the loop must produce an Observation like `Error: could not parse action` and feed it back into the next prompt rather than crashing — this is what makes the `max_steps` guard observable.

5. Write the loop as `run(max_steps: int, llm: Callable[[str], str] = fake_llm) -> list[dict]` (the `llm` parameter lets the never-answering variant be injected). Each iteration appends a step record with keys `step`, `thought`, `action`, `observation`, `prompt_tokens`, `completion_tokens`, `cumulative_cost`. Token counts use the stdlib-only approximation `len(text) // 4`: `prompt_tokens = len(prompt) // 4`, `completion_tokens = len(model_output) // 4`; `cumulative_cost` is the running sum of `prompt_tokens + completion_tokens` across all steps so far. Terminate when the model output contains `Answer:`, or unconditionally when `step_count >= max_steps` — check the guard at the top of the loop body so the loop provably cannot exceed the cap.

6. Add `main()` under `if __name__ == "__main__":` that prints the step trace with per-step costs, then runs the inline assert self-check (ponytail-style `demo()` per this repo's AGENTS.md conventions): `assert len(trace) <= max_steps`, `assert any(step["action"] for step in trace)`, and a second run with `max_steps=2` against the never-answering model asserting forced termination (`assert len(trace2) == 2`).

7. Add `scripts/test_react_loop.py` mirroring the self-check as pytest tests so `uv run pytest` covers it (`testpaths` in `pyproject.toml` already includes `scripts/`). Import the module directly with `from react_loop import run` — this works because `pythonpath = ["scripts"]` is configured; the `importlib.util.spec_from_file_location` pattern used by `scripts/test_chatgpt_login.py` is only needed for hyphenated filenames like `chatgpt-login.py`, not for `react_loop.py`.

8. Verify: `uv run python scripts/react_loop.py` prints a terminating trace with per-step costs and exits 0; `uv run pytest scripts/test_react_loop.py` passes.

<details><summary>Extra context</summary>

9. Per repo AGENTS.md, the PR description must link an Actions run showing the script and the pytest file executing successfully (a feature, so no bug-repro link is needed, but a green run of the changed path is required) and reference the requesting issue https://github.com/bacluc-agent/agent-todo/issues/227 and the origin research https://github.com/bacluc-agent/agent-todo/issues/76.

</details>
```

#### Agent-ignore model-cache snapshot #49

[bacluc-agent/agent-todo#49](https://github.com/bacluc-agent/agent-todo/issues/49) is **agent-ignore** and **data-only**: its body is a historical JSON model-availability snapshot, captured at the source issue update on **2026-12-12T06:01:51Z**, with all entries checked at **2026-12-12T06:01:00Z**. The exact JSON source is preserved at [#49](https://github.com/bacluc-agent/agent-todo/issues/49). The similarly numbered [bacluc-agent-org/agent-runner-2#49](https://github.com/bacluc-agent-org/agent-runner-2/issues/49) mirrors research [#76](https://github.com/bacluc-agent/agent-todo/issues/76), not this cache; neither source is an implementation request. Do not treat this cache as research-derived or implement it.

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
