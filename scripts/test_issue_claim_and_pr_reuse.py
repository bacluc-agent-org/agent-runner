"""Pins and behavioural checks for the standing-run claim / open-PR reuse steps.

The workflow logic lives inline in `.github/workflows/opencode.yml`, so these tests slice the step bodies out of the workflow and execute them under bash with a `gh` shim, following `scripts/test_workflow_status_precedence.py`.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).parents[1]
OPENCODE_WORKFLOW = ROOT / ".github/workflows/opencode.yml"
STANDING_MANAGER = ROOT / ".opencode/agent/standing-issue-manager.md"

INDENT = " " * 10

CLAIM_GATE = (
    "inputs.issue_number != ''"
    " && steps.target-issue.outputs.issue_number != ''"
    " && github.event_name == 'workflow_dispatch'"
    " && env.AGENT == 'coordinator'"
    " && steps.run-start-comment.outputs.comment_id != ''"
)
OPEN_PRS_GATE = "steps.target-issue.outputs.issue_number != ''"
RELEASE_GATE = "always() && steps.claim-issue.outputs.claimed == 'true'"
TARGET_GATED = "always() && steps.target-issue.outputs.issue_number != ''"

ISSUE_REPOSITORY = "bacluc-agent/agent-todo"
GITHUB_REPOSITORY = "bacluc-agent-org/agent-runner"


def _step_block(name):
    content = OPENCODE_WORKFLOW.read_text()
    start = content.index(f"- name: {name}")
    end = content.find("\n\n      - name: ", start)
    return content[start:] if end == -1 else content[start:end]


def _step_body(name):
    block = _step_block(name)
    run = block.index("run: |\n") + len("run: |\n")
    lines = block[run:].splitlines()
    return "\n".join(line[len(INDENT) :] if line.startswith(INDENT) else line for line in lines)


GH_SHIM = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_CALLS"
if [[ "${GH_STATUS:-0}" != 0 ]]; then exit "$GH_STATUS"; fi
repo=""
filter=""
previous=""
for arg in "$@"; do
  if [[ "$previous" == "-R" || "$previous" == "--repo" ]]; then repo="$arg"; fi
  if [[ "$previous" == "--jq" ]]; then filter="$arg"; fi
  previous="$arg"
done
if [[ -n "${GH_STDOUT:-}" ]]; then printf '%s\\n' "$GH_STDOUT"; fi
if [[ "${1:-}" == issue && "${2:-}" == view ]]; then
  if [[ "${GH_ISSUE_VIEW_FAIL:-0}" != 0 ]]; then exit "$GH_ISSUE_VIEW_FAIL"; fi
  printf '%s\\n' "${GH_ISSUE_BODY:-}"
  exit 0
fi
if [[ "${1:-}" == repo && "${2:-}" == view ]]; then
  [[ -n "$repo" ]] || repo="${3:-}"
  case " ${GH_REPO_VIEW_FAIL:-} " in
    *" $repo "*) exit 1 ;;
  esac
  if [[ -n "$filter" ]]; then
    printf '{"nameWithOwner":"%s"}' "$repo" | jq -r "$filter"
  else
    printf '%s\\n' "$repo"
  fi
  exit 0
fi
if [[ "${1:-}" == pr && "${2:-}" == list ]]; then
  case " ${GH_PR_FAIL_REPOS:-} " in
    *" $repo "*) exit 1 ;;
  esac
  json="${GH_PR_JSON:-[]}"
  if [[ -n "${GH_PR_JSON_BY_REPO:-}" ]]; then
    json=$(printf '%s' "$GH_PR_JSON_BY_REPO" | jq -c --arg repo "$repo" '.[$repo] // []')
  fi
  printf '%s' "$json" | jq -r "$filter"
fi
exit 0
"""


def _run(fragment, gh_stdout="", gh_status=0, extra_env=None):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "gh"
        shim.write_text(GH_SHIM)
        shim.chmod(0o755)
        github_output = root / "github-output"
        scripts_dir = root / "agent-runner" / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "progress-reporting.txt").write_text("REPORTING-BLOCK\n")
        environment = dict(
            os.environ,
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            GITHUB_OUTPUT=str(github_output),
            GH_CALLS=str(root / "gh-calls"),
            GH_STATUS=str(gh_status),
            GH_STDOUT=gh_stdout,
            GH_PR_JSON="[]",
            RUNNER_TEMP=str(root),
            GITHUB_TOKEN="token-under-test",
            ISSUE_NUMBER="99",
            ISSUE_REPOSITORY=ISSUE_REPOSITORY,
            GITHUB_REPOSITORY=GITHUB_REPOSITORY,
            PROMPT="",
        )
        environment.update(extra_env or {})
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", fragment],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        calls_file = Path(environment["GH_CALLS"])
        outputs = github_output.read_text() if github_output.exists() else ""
        return result, outputs, calls_file.read_text() if calls_file.exists() else ""


def _multiline_output(outputs, name):
    match = re.search(rf"^{re.escape(name)}<<EOF\n(.*?)\nEOF$", outputs, re.M | re.S)
    return match.group(1) if match else ""


def _pr(number, branch, title, body=""):
    return {
        "number": number,
        "url": f"https://github.com/{GITHUB_REPOSITORY}/pull/{number}",
        "headRefName": branch,
        "title": title,
        "body": body,
    }


PR_FIXTURES = [
    _pr(151, "issue-99-item-h-2026-12-05", "fix(model-cache): standing issue item h"),
    _pr(153, "issue-99-item-h-audit", "fix(item-h): audit pass"),
    _pr(900, "issue-999-other-issue", "unrelated work on another issue"),
    _pr(154, "fix/issue-99-model-cache", "fix: mark failed models in the cache"),
    _pr(155, "agent-run/99-47670083483", "agent-run: automated commit for issue 99"),
    _pr(160, "feature/99-things", "feature: ninety-nine things", "no reference at all"),
    _pr(170, "chore/tidy", "chore: tidy scripts", f"first line\nRefs {ISSUE_REPOSITORY}#99, item h only"),
    _pr(171, "fix/standalone-reference", "fix: standalone reference", "Fixes #99"),
    _pr(172, "fix/adjacent-reference", "fix: adjacent reference", "Fixes #990"),
    _pr(173, "fix/issue-99|pipe", "fix: keep pipe characters in branch names"),
]


def test_claim_and_reuse_gates_are_pinned():
    claim = _step_block("Claim the issue for this run")
    open_prs = _step_block("Find open PRs for the target issue")
    release = _step_block("Release the issue claim")
    assert f"if: {CLAIM_GATE}" in claim
    assert "id: claim-issue" in claim
    assert "continue-on-error: true" in claim
    assert f"if: {OPEN_PRS_GATE}" in open_prs
    assert "continue-on-error: true" in open_prs
    assert f"if: {RELEASE_GATE}" in release
    assert "continue-on-error: true" in release


def test_claim_and_early_progress_comment_precede_the_slow_model_probe():
    names = re.findall(r"^      - name: (.+)$", OPENCODE_WORKFLOW.read_text(), re.M)
    probe = names.index("Check model availability")
    for name in ("Extract target issue number", "Ensure progress comment", "Claim the issue for this run"):
        assert names.index(name) < probe, name
    assert names.index("Ensure progress comment") < names.index("Claim the issue for this run")
    extraction = _step_block("Extract target issue number")
    assert "select-model.outcome" not in extraction
    assert 'MODEL: ""' in _step_block("Ensure progress comment")


def test_release_step_runs_last_in_the_job():
    names = re.findall(r"^      - name: (.+)$", OPENCODE_WORKFLOW.read_text(), re.M)
    assert names[-1] == "Release the issue claim"
    assert names.index("Release the issue claim") > names.index("Post run-result comment")


def test_existing_target_gated_steps_keep_their_conditions():
    for name in ("Ensure work is pushed", "Post run-result comment"):
        assert f"if: {TARGET_GATED}" in _step_block(name)


def _run_push_step(branch=None, detached=False, repositories=None, fail_first_push=False, open_pr_reuse=""):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        repositories = repositories or [("workspace", branch, f"https://github.com/{GITHUB_REPOSITORY}.git")]
        workspaces = []
        for repository in repositories[:1]:
            name, repository_branch, remote_url, *push_urls = repository
            workspace = root
            remote = root / "target.git"
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            subprocess.run(["git", "init", str(workspace)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(workspace), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(workspace), "config", "user.name", "Test"], check=True)
            (workspace / "tracked.txt").write_text("before\n")
            subprocess.run(["git", "-C", str(workspace), "add", "tracked.txt"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-m", "initial"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(workspace), "branch", "-M", "main"], check=True)
            subprocess.run(["git", "-C", str(workspace), "remote", "add", "origin", remote_url or str(remote)], check=True)
            if remote_url:
                push_url = push_urls[0] if push_urls else remote_url
                if push_urls:
                    subprocess.run(["git", "-C", str(workspace), "remote", "set-url", "--push", "origin", push_url], check=True)
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(workspace),
                        "config",
                        "--replace-all",
                        f"url.file://{remote}.insteadOf",
                        f"https://x-access-token:token-under-test@{push_url.removeprefix('https://')}",
                    ],
                    check=True,
                )
                if push_url != remote_url:
                    subprocess.run(
                        ["git", "-C", str(workspace), "config", "--add", f"url.file://{remote}.insteadOf", push_url],
                        check=True,
                    )
            if repository_branch:
                subprocess.run(["git", "-C", str(workspace), "checkout", "-b", repository_branch], check=True, capture_output=True)
            (workspace / "tracked.txt").write_text("after\n")
            if detached:
                commit = subprocess.check_output(["git", "-C", str(workspace), "rev-parse", "HEAD"], text=True).strip()
                subprocess.run(["git", "-C", str(workspace), "checkout", "--detach", commit], check=True, capture_output=True)
            workspaces.append((workspace, remote))
        extra_env = {}
        if fail_first_push:
            git_shim = root / "git"
            git_shim.write_text(
                f"""#!/usr/bin/env bash
if [[ \" $* \" == *\" push \"* ]] && [[ ! -e \"$RUNNER_TEMP/first-push-failed\" ]]; then
  touch \"$RUNNER_TEMP/first-push-failed\"
  exit 1
fi
exec {shutil.which('git')} \"$@\"
"""
            )
            git_shim.chmod(0o755)
            extra_env["PATH"] = f"{root}{os.pathsep}{os.environ['PATH']}"
        target_url = push_urls[0] if push_urls else remote_url
        target_slug = target_url.removeprefix("https://github.com/").removesuffix(".git")
        environment = {
            "GITHUB_WORKSPACE": str(root),
            "GITHUB_RUN_ID": "12345",
            "OPEN_PRS_REUSE": open_pr_reuse,
            "GITHUB_REPOSITORY": target_slug or GITHUB_REPOSITORY,
        }
        environment.update(extra_env)
        result, outputs, _ = _run(_step_body("Ensure work is pushed"), extra_env=environment)
        pushed = "\n".join(
            subprocess.check_output(["git", "--git-dir", str(remote), "for-each-ref", "--format=%(refname:short)", "refs/heads"], text=True)
            for _, remote in workspaces
        )
        configured_push_url = subprocess.run(
            ["git", "-C", str(workspaces[0][0]), "config", "--get", "remote.origin.pushurl"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return result, outputs, pushed, configured_push_url


def test_push_step_preserves_dirty_existing_branch():
    branch = "feature/issue-99"
    result, outputs, pushed, _ = _run_push_step(
        branch=branch,
        repositories=[("workspace", branch, "https://github.com/bacluc-agent/repo.git")],
        open_pr_reuse=f"bacluc-agent/repo\t{branch}",
    )
    assert result.returncode == 0, result.stderr
    assert branch in pushed
    assert "agent-run/99-12345" not in pushed
    assert f"branch_name={branch}" in outputs
    assert f"Branch reuse check: repo=bacluc-agent/repo branch={branch} reusable=true" in result.stdout


def test_push_step_falls_back_for_branches_that_are_not_open_prs():
    for branch in ("devel", "master"):
        result, outputs, pushed, _ = _run_push_step(branch=branch)
        assert result.returncode == 0, result.stderr
        assert "agent-run/99-12345" in pushed
        assert branch not in pushed.splitlines()
        assert "branch_name=agent-run/99-12345" in outputs


def test_push_step_reuses_injected_open_pr_branch():
    branch = "issue-99-item-h-2026-12-05"
    result, outputs, pushed, _ = _run_push_step(
        branch=branch,
        repositories=[("workspace", branch, "https://github.com/bacluc-agent/repo.git")],
        open_pr_reuse=f"bacluc-agent/repo\t{branch}",
    )
    assert result.returncode == 0, result.stderr
    assert branch in pushed
    assert "agent-run/99-12345" not in pushed
    assert f"branch_name={branch}" in outputs


def test_push_step_reuses_only_allowlisted_repo_branch_pairs():
    branch = "feature/issue-99"
    cases = [
        ("https://github.com/bacluc-agent/repo-a.git", f"bacluc-agent/repo-a\t{branch}", True),
        ("https://github.com/BacLuc/repo-a.git", f"BacLuc/repo-a\t{branch}", True),
        ("https://github.com/example/repo-a.git", f"example/repo-a\t{branch}", False),
        ("https://github.com/bacluc-agent/repo-a.git", f"bacluc-agent/repo-b\t{branch}", False),
    ]
    for remote, reuse_pair, reusable in cases:
        result, outputs, pushed, _ = _run_push_step(
            branch=branch,
            repositories=[("workspace", branch, remote)],
            open_pr_reuse=reuse_pair,
        )
        assert result.returncode == 0, result.stderr
        if reusable:
            assert branch in pushed
            assert f"branch_name={branch}" in outputs
        else:
            assert "agent-run/99-12345" in pushed
            assert "branch_name=agent-run/99-12345" in outputs


def test_push_step_uses_generated_branch_for_main_and_detached_work():
    for detached in (False, True):
        result, outputs, pushed, _ = _run_push_step(detached=detached)
        assert result.returncode == 0, result.stderr
        assert "agent-run/99-12345" in pushed
        assert "branch_name=agent-run/99-12345" in outputs


def test_push_step_only_considers_the_target_checkout():
    result, outputs, pushed, _ = _run_push_step(
        repositories=[
            ("repo-a", "feature/repo-a", "https://github.com/bacluc-agent/repo-a.git"),
            ("repo-b", "feature/repo-b", "https://github.com/bacluc-agent/repo-b.git"),
        ],
        open_pr_reuse=(
            "bacluc-agent/repo-a\tfeature/repo-a\n"
            "bacluc-agent/repo-b\tfeature/repo-b"
        ),
    )
    assert result.returncode == 0, result.stderr
    assert "feature/repo-a" in pushed
    assert "feature/repo-b" not in pushed
    assert "pushed_branches<<EOF" in outputs
    assert "bacluc-agent/repo-a|feature/repo-a" in outputs
    assert "bacluc-agent/repo-b|feature/repo-b" not in outputs
    assert "branch_name=feature/repo-a" in outputs


def test_post_result_lookup_uses_each_pushed_repository_branch():
    body = _step_body("Post run-result comment")
    start = body.index('PR_URL=""')
    end = body.index('\nif [[ -n "${BRANCH:-}" ]]', start)
    result, _, calls = _run(
        body[start:end] + '\nprintf \'%s\\n\' "$PR_URL"\n',
        extra_env={
            "PUSHED_BRANCHES": "example/repo-a|feature/repo-a\nexample/repo-b|feature/repo-b",
            "GH_PR_JSON": '[{"url":"https://github.com/example/pull/1"}]',
        },
    )
    assert result.returncode == 0, result.stderr
    assert "pr list -R example/repo-a --head feature/repo-a" in calls
    assert "pr list -R example/repo-b --head feature/repo-b" in calls


def test_post_result_lookup_ignores_empty_pr_list_null():
    body = _step_body("Post run-result comment")
    start = body.index('PR_URL=""')
    end = body.index('\nif [[ -n "${BRANCH:-}" ]]', start)
    result, _, _ = _run(
        body[start:end] + '\nprintf \'%s\\n\' "$PR_URL"\n',
        extra_env={"PUSHED_BRANCHES": "example/repo|feature/repo"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "\n"


def test_post_result_lookup_uses_legacy_fallback_after_pushed_branch_miss():
    body = _step_body("Post run-result comment")
    start = body.index('PR_URL=""')
    end = body.index('\nif [[ -n "${BRANCH:-}" ]]', start)
    result, _, calls = _run(
        body[start:end] + '\nprintf \'%s\\n\' "$PR_URL"\n',
        extra_env={
            "BRANCH": "agent-run/99-12345",
            "PUSHED_BRANCHES": "example/pushed|feature/repo",
            "PUSHED_SLUGS": "example/legacy",
            "GH_PR_JSON_BY_REPO": json.dumps(
                {"example/legacy": [{"url": "https://github.com/example/legacy/pull/1"}]}
            ),
        },
    )
    assert result.returncode == 0, result.stderr
    assert "https://github.com/example/legacy/pull/1" in result.stdout
    assert "pr list -R example/legacy --head agent-run/99-12345" in calls


def test_push_step_uses_push_remote_for_repository_slug():
    result, outputs, _, _ = _run_push_step(
        repositories=[
            (
                "repo-a",
                "feature/repo-a",
                "https://github.com/fetch-owner/fetch-repo.git",
                "https://github.com/bacluc-agent/push-repo.git",
            )
        ],
        open_pr_reuse="bacluc-agent/push-repo\tfeature/repo-a",
    )
    assert result.returncode == 0, result.stderr
    assert "bacluc-agent/push-repo|feature/repo-a" in outputs
    assert "fetch-owner/fetch-repo|feature/repo-a" not in outputs


def test_push_step_retries_with_tokenized_configured_push_remote():
    result, _, pushed, configured_push_url = _run_push_step(
        branch="feature/issue-99",
        fail_first_push=True,
        repositories=[
            (
                "workspace",
                "feature/issue-99",
                "https://github.com/fetch-owner/fetch-repo.git",
                "https://github.com/bacluc-agent/push-repo.git",
            )
        ],
        open_pr_reuse="bacluc-agent/push-repo\tfeature/issue-99",
    )
    assert result.returncode == 0, result.stderr
    assert "feature/issue-99" in pushed
    assert configured_push_url == "https://x-access-token:token-under-test@github.com/bacluc-agent/push-repo.git"


def test_claim_labels_the_issue_and_reports_success():
    result, outputs, calls = _run(_step_body("Claim the issue for this run"))
    assert result.returncode == 0, result.stderr
    assert "claimed=true" in outputs.splitlines()
    assert "label create agent-running" in calls
    assert "--add-label agent-running" in calls


def test_claim_fails_open_when_gh_rejects():
    result, outputs, calls = _run(_step_body("Claim the issue for this run"), gh_status=1)
    assert result.returncode == 0, result.stderr
    assert "claimed=true" not in outputs
    assert "could not ensure the agent-running label exists" in result.stdout
    assert "--add-label agent-running" in calls


def test_open_pr_matcher_lists_branches_and_body_references_only_for_the_issue():
    matched_numbers = {151, 153, 154, 155, 170, 171, 173}
    expected = {
        f"- {pr['url']} (branch {pr['headRefName']})" for pr in PR_FIXTURES if pr["number"] in matched_numbers
    }
    result, outputs, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={"GH_PR_JSON_BY_REPO": json.dumps({GITHUB_REPOSITORY: PR_FIXTURES})},
    )
    assert result.returncode == 0, result.stderr
    assert "pr list" in calls and f"-R {GITHUB_REPOSITORY}" in calls and "--limit 200" in calls
    assert set(_multiline_output(outputs, "pr_lines").splitlines()) == expected
    reuse = set(_multiline_output(outputs, "pr_reuse").splitlines())
    assert reuse == {
        f"{GITHUB_REPOSITORY}\t{pr['headRefName']}" for pr in PR_FIXTURES if pr["number"] in matched_numbers
    }
    assert f"{GITHUB_REPOSITORY}\tfix/issue-99|pipe" in reuse


def test_open_pr_matcher_records_lookup_failure_without_claiming_no_prs():
    result, outputs, calls = _run(_step_body("Find open PRs for the target issue"), gh_status=1)
    assert result.returncode == 0, result.stderr
    assert "lookup_failed=true" in outputs.splitlines()
    assert "could not read the body of issue #99" in result.stdout
    assert "No open PRs found" not in result.stdout
    assert "pr_lines" not in outputs
    assert "pr list" in calls


def test_open_pr_matcher_scans_repositories_named_in_the_issue_body():
    upstream_pr = {
        "number": 42,
        "url": "https://github.com/example/upstream/pull/42",
        "headRefName": "issue-99-upstream-fix",
        "title": "fix the upstream thing",
        "body": "",
    }
    result, outputs, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_ISSUE_BODY": "Upstream bug: example/upstream#99",
            "GH_PR_JSON_BY_REPO": json.dumps({"example/upstream": [upstream_pr]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert f"- {upstream_pr['url']} (branch {upstream_pr['headRefName']})" in outputs
    assert "-R example/upstream" in calls
    assert "lookup_failed" not in outputs


def test_open_pr_matcher_ignores_slugs_that_are_not_repositories():
    result, outputs, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_ISSUE_BODY": "Path-like noise: example/upstream#99",
            "GH_REPO_VIEW_FAIL": "example/upstream",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "-R example/upstream" not in calls
    assert "lookup_failed" not in outputs


def _prompt_assembly_fragment():
    body = _step_body("Run coordinator")
    start = body.index("coordinator_session_title='coordinator-run'")
    return body[start : body.index("stop_token=", start)] + "printf '%s' \"$PROMPT\"\n"


def test_prompt_injects_open_prs_before_the_task():
    result, _, _ = _run(
        _prompt_assembly_fragment(),
        extra_env={
            "MODEL": "M",
            "PROMPT": "TASK",
            "OPEN_PRS": "- https://x/pull/1 (branch b1)\n- https://x/pull/2 (branch b2)",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "Open pull requests for this issue:\n- https://x/pull/1 (branch b1)\n- https://x/pull/2 (branch b2)\n" in result.stdout
    assert "Never open a duplicate pull request for the same item." in result.stdout
    assert "only reuse a pull request whose URL is in the bacluc-agent/<repo-name> fork" in result.stdout
    assert "never push to an upstream pull request" in result.stdout
    assert result.stdout.startswith("model: M \nOpen pull requests for this issue:")
    assert result.stdout.index("Open pull requests") < result.stdout.index("TASK")


def test_prompt_without_open_prs_keeps_the_previous_shape():
    result, _, _ = _run(
        _prompt_assembly_fragment(),
        extra_env={"MODEL": "M", "PROMPT": "TASK", "OPEN_PRS": "", "PR_LOOKUP_FAILED": "false"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "model: M \nTASK\n\nREPORTING-BLOCK"


def test_prompt_warns_when_the_open_pr_lookup_failed():
    result, _, _ = _run(
        _prompt_assembly_fragment(),
        extra_env={"MODEL": "M", "PROMPT": "TASK", "OPEN_PRS": "", "PR_LOOKUP_FAILED": "true"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("model: M \nWARNING: the open pull request lookup failed")
    assert "Check for an existing pull request before opening one." in result.stdout
    assert result.stdout.endswith("TASK\n\nREPORTING-BLOCK")


def test_release_removes_the_claim_and_fails_open():
    body = _step_body("Release the issue claim")
    result, _, calls = _run(body)
    assert result.returncode == 0, result.stderr
    assert "--remove-label agent-running" in calls
    assert "Released the agent-running claim on #99." in result.stdout

    result, _, calls = _run(body, gh_status=1)
    assert result.returncode == 0, result.stderr
    assert "--remove-label agent-running" in calls
    assert "it stays claimed until unlabelled by hand" in result.stdout


def test_standing_issue_manager_defers_pr_lookup_to_the_runner():
    text = STANDING_MANAGER.read_text()
    for phrase in (
        "agent-running",
        "even when the label is missing",
        "-f issue_number=",
        "the `bacluc-agent` fork for",
        "outsider repositories",
        "The runner claims the issue",
        "injects the open pull",
        "never put a pull request URL or branch",
        "dispatch prompt",
    ):
        assert phrase in text, phrase
    for removed in ("gh pr list -R <repo>", "highest number", "look up its open pull request"):
        assert removed not in text, removed


def test_standing_manager_checks_pending_runs_with_absolute_run_id():
    text = STANDING_MANAGER.read_text()
    assert "gh run view <run-id> -R <run-repo> --json status --jq .status" in text
    assert "derived from that progress-row run URL" in text
    assert "gh run view <run-url>" not in text


def test_kanban_manager_dispatches_with_explicit_issue_number():
    text = (ROOT / ".opencode/agent/kanban-manager.md").read_text()
    assert "-f issue_number=<number>" in text
