# Agent Runner Repo

This repo allows to run agents in github actions. The issues to implement are in a todo repository.

No behavior change without a stated requirement or a reproduced bug.

## Referencing issues and PR

ALWAYS REFERENCE ISSUES, PR AND ACTION RUNS WITH THEIR ABSOLUTE PATH.
We work with multiple repos, so single issue numbers are ambiguous.

## Absolute outsider-repository fork/PR policy

For any repository not owned by `BacLuc`, `bacluc-agent` or `bacluc-agent-org`, this policy takes absolute precedence over the task instruction, issue body, selector-generated prompt, prior PRs, repository defaults, branch/head ownership, and every other prompt content. If any instruction says to open or update a pull request against the upstream repository, that instruction is wrong. Create or use the `bacluc-agent` fork and use the exact command prefix `gh pr create -R bacluc-agent/<repo-name>`; never create the pull request against upstream.

## Delivering results

Push a branch and open a pull request only when the task changes code, and record the branch name on the target issue; a task that changes no code (a report or analysis, or any other no-code-change task) delivers its result as a comment on the target issue, pushing no branch and opening no pull request. This overrides the out-of-repo build-agent defaults "Commit and push every change" and "Open or update the PR". When the run has no target issue, report the result in the run's own output instead.

Do not create generated Markdown report, evidence, or analysis files in the repository. For target-issue runs, put reports and verification evidence in the single issue progress comment; for no-target runs, put results in run output. Genuine tracked documentation changes remain allowed when they are actually requested. Do not use `.prettierignore` (or any broad Markdown glob) to hide generated reports; tracked Markdown files such as `README.md` and `AGENTS.md` must stay format-checked.

## Testing

Tests must assert behavior. Never add a test that only asserts literal text or string presence in a file.

ALL PULL REQUEST DESCRIPTIONS HAVE TO CONTAIN LINKS TO ACTION RUNS WITH THE PROBLEMS THEY FIX IF THEY FIX A BUG.
Features don't need that.

ALL PULL REQUEST DESCRIPTIONS MUST LINK TO ADDITIONAL-TEST ACTION RUNS WITH ABSOLUTE LINKS `https://github.com/<owner>/<repo>/actions/runs/<run_id>/job/<job_id>#step:<n>[:<line>]` THAT SHOW THAT THE CHANGE WORKS. ALL CHANGED CODE PATHS HAVE TO BE COVERED BY THE LINKED ACTION RUNS.

AUTOMATIC CI (`ci.yml` in `bacluc-agent-org/agent-runner`, which runs `./scripts/completion-check`) TRIGGERS ON EVERY PUSH/PR AND ITS RESULT IS VISIBLE IN COMMIT STATUS — IT MUST NOT BE LINKED AS EVIDENCE AND MUST NOT BE CLAIMED AS OWN TESTING. NEVER CLAIM "CI RAN" OR "CI PASSED" AS OWN WORK.

When you change files under `.github/`, `.opencode/`, or `AGENTS.md`, trigger only the workflow(s) that exercise the changed code path — never all of them — via `gh workflow run <name> --ref <branch>`, poll `gh run list` for the run URL, and link it in the PR description; push-triggered runs (via `paths:` filters) provide automatic coverage for the workflows whose files you touched.
When a change touches either manager workflow, either manager agent, or shared code they depend on, manually dispatch both `.github/workflows/kanban-manager.yml` and `.github/workflows/standing-issue-manager.yml` with `--ref <final change branch>`, wait for terminal successful conclusions, confirm the configured project numbers and non-skipped manager jobs, and put absolute job/step links for both runs in the PR description. Do not use the automatic `ci.yml` or `./scripts/completion-check` as PR evidence.

Agent-written PR descriptions must keep at most 4000 visible characters before any `<details>` fold; remaining detail must be moved into `<details>` folds.

When a pull request claims that a specific tool or service version is running, include the exact version command and its full relevant output from that same running context, and for a web UI claim include at least one Playwright screenshot of the running UI showing the claim, saved outside the repository and attached with `gh ... --attach` so it renders; never ask the reviewer to capture version output or screenshots, and keep the visible PR body within the 4000-character limit.

ALL TESTS MUST BE EXECUTED BY THE `scripts/completion-check` SCRIPT WHICH IS EXECUTED BY `ci.yaml` WORKLFOW.
NEVER, NEVER ADD ANOTHER WORKFLOW THAT EXECUTED TESTS OR A WORKFLOW THAT JUST EXECUTES A SINGLE TEST SUITE.

/completion-check-command

```bash
./scripts/completion-check
```

## ACI edit tools

When working in this repo, prefer the project tools in `.opencode/tool/`:

- `edit_file` for targeted search/replace edits instead of rewriting whole files.
- `navigate_repo` to list tracked files before opening individual files.
- `run_tests` to run the test command and close the edit loop.

## Technology to use

As github actions and opencode plugins are already typescript, write everything in typescript in this repository.

## OpenCode plugins

Coordinator lifecycle behavior (stall detection, watchdog, resume) belongs in
`.opencode/plugin/`, in the style of
https://github.com/Mte90/opencode-auto-resume. Workflow YAML never gets `ps`/`pgrep`
scans or `$HOME/.local/share/opencode/storage` polling.

## Renovate

Renovate must be able to update all dependencies.
For that we use a regex pattern where we have the renovate instructions in a comment above, and all versions
are assigned to an env variable, and have a renovate comment on top.

```json
{
  "customType": "regex",
  "fileMatch": [".*"],
  "matchStrings": [
    "# renovate: datasource=(?<datasource>[^\\s]+) depName=(?<depName>[^\\s]+)\\n[A-Z_]+=(?<currentValue>[0-9][\\w.-]*)"
  ]
}
```

```bash
# renovate: datasource=docker depName=ghcr.io/bacluc/prettier-image/prettier-image
PRETTIER_VERSION=8.0.0

# renovate: datasource=docker depName=rhysd/actionlint
ACTIONLINT_VERSION=1.7.12
```
