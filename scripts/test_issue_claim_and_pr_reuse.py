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

INDENT = " " * 10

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
if [[ "${1:-}" == label && "${2:-}" == create && "${GH_LABEL_CREATE_STATUS:-0}" != 0 ]]; then exit "$GH_LABEL_CREATE_STATUS"; fi
if [[ "${1:-}" == issue && "${2:-}" == edit && "${GH_ISSUE_EDIT_STATUS:-0}" != 0 ]]; then exit "$GH_ISSUE_EDIT_STATUS"; fi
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
  if [[ "$filter" == *labels* ]]; then
    printf '%s\\n' "${GH_ISSUE_LABELS:-}"
    [[ -f "${GH_LABELS_FILE:-}" ]] && cat "$GH_LABELS_FILE"
  elif [[ "$*" == *"--json number,state"* ]]; then
    printf '{"number":%s,"state":"OPEN"}\\n' "${ISSUE_NUMBER:-99}"
  else
    printf '%s\\n' "${GH_ISSUE_BODY:-}"
  fi
  exit 0
fi
if [[ "${1:-}" == issue && "${2:-}" == edit && "$*" == *"--add-label"* ]]; then
  label="${@: -1}"
  printf '%s\\n' "$label" > "${GH_LABELS_FILE:?}"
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
if [[ "${1:-}" == api && "${2:-}" == --paginate && "${3:-}" == repos/*/pulls* ]]; then
  api_repo="${3#repos/}"
  api_repo="${api_repo%%/pulls*}"
  json="${GH_PR_JSON:-[]}"
  if [[ -n "${GH_PR_JSON_BY_REPO:-}" ]]; then
    json=$(printf '%s' "$GH_PR_JSON_BY_REPO" | jq -c --arg repo "$api_repo" '.[$repo] // []')
  fi
  printf '%s' "$json" | jq -r "$filter"
fi
exit 0
"""


def _run(fragment, gh_stdout="", gh_status=0, extra_env=None, fake_git=False):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "gh"
        shim.write_text(GH_SHIM)
        shim.chmod(0o755)
        if fake_git:
            git_shim = bin_dir / "git"
            git_shim.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$GIT_CALLS\"\n")
            git_shim.chmod(0o755)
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
            GITHUB_RUN_ID="12345",
            PROMPT="",
            GH_LABELS_FILE=str(root / "labels"),
            GIT_CALLS=str(root / "git-calls"),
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
        calls = calls_file.read_text() if calls_file.exists() else ""
        git_calls = root / "git-calls"
        if git_calls.exists():
            calls += git_calls.read_text()
        return result, outputs, calls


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


def _run_push_step(
    branch=None,
    detached=False,
    repositories=None,
    fail_first_push=False,
    open_pr_reuse="",
    github_repository=None,
):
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
            "GITHUB_REPOSITORY": github_repository or target_slug or GITHUB_REPOSITORY,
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


def test_push_step_rejects_outsider_upstream_for_outsider_target():
    result, _, _, _ = _run_push_step(
        branch="feature/issue-99",
        repositories=[("workspace", "feature/issue-99", "https://github.com/example/target-repo.git")],
        open_pr_reuse="example/target-repo\tfeature/issue-99",
        github_repository="example/target-repo",
    )
    assert result.returncode != 0
    assert "Refusing to push outsider upstream" in result.stderr


def test_push_step_accepts_derived_bacluc_agent_fork_for_outsider_target():
    result, outputs, pushed, _ = _run_push_step(
        branch="feature/issue-99",
        repositories=[("workspace", "feature/issue-99", "https://github.com/bacluc-agent/target-repo.git")],
        open_pr_reuse="bacluc-agent/target-repo\tfeature/issue-99",
        github_repository="example/target-repo",
    )
    assert result.returncode == 0, result.stderr
    assert "feature/issue-99" in pushed
    assert "branch_name=feature/issue-99" in outputs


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


def test_prompt_derived_issue_is_extracted_and_claimed():
    extraction = _step_body("Extract target issue number")
    claim = _step_body("Claim the issue for this run")
    fragment = "\n".join(
        [
            extraction,
            'ISSUE_NUMBER="$(sed -n \'s/^issue_number=//p\' "$GITHUB_OUTPUT")"',
            claim,
        ]
    )
    result, outputs, calls = _run(
        fragment,
        extra_env={
            "INPUT_ISSUE_NUMBER": "",
            "PROMPT": "Implement https://github.com/bacluc-agent/agent-todo/issues/452",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "issue_number=452" in outputs
    assert "claimed=true" in outputs.splitlines()
    assert "label create agent-running-12345" in calls
    assert "--add-label agent-running-12345" in calls


def test_claim_failure_blocks_coordinator_execution():
    claim = _step_body("Claim the issue for this run")
    fragment = f'{claim}\nif grep -Fxq "claimed=true" "$GITHUB_OUTPUT"; then printf coordinator-started; fi'
    result, outputs, calls = _run(fragment, gh_status=1)
    assert result.returncode != 0
    assert "claimed=true" not in outputs
    assert "coordinator-started" not in result.stdout
    assert "--add-label agent-running-12345" not in calls


def test_claim_blocks_plain_and_any_scoped_existing_claim():
    claim = _step_body("Claim the issue for this run")
    for labels in ("agent-running", "agent-running-67890", "agent-running-other-run"):
        result, outputs, calls = _run(claim, extra_env={"GH_ISSUE_LABELS": labels})
        assert result.returncode != 0
        assert "claimed=true" not in outputs
        assert "--add-label agent-running-12345" not in calls


def test_claim_add_failure_blocks_coordinator_execution():
    claim = _step_body("Claim the issue for this run")
    fragment = f'{claim}\nif grep -Fxq "claimed=true" "$GITHUB_OUTPUT"; then printf coordinator-started; fi'
    result, outputs, calls = _run(
        fragment,
        extra_env={"GH_LABEL_CREATE_STATUS": "0", "GH_ISSUE_EDIT_STATUS": "1"},
    )
    assert result.returncode != 0
    assert "claimed=true" not in outputs
    assert "coordinator-started" not in result.stdout
    assert "--add-label agent-running-12345" in calls


def test_open_pr_matcher_lists_branches_and_body_references_only_for_the_issue():
    result, outputs, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_PR_JSON_BY_REPO": json.dumps(
                {GITHUB_REPOSITORY: [PR_FIXTURES[0], PR_FIXTURES[2], PR_FIXTURES[6]]}
            )
        },
    )
    assert result.returncode == 0, result.stderr
    assert "pr list" in calls and f"-R {GITHUB_REPOSITORY}" in calls and "--limit 200" in calls
    assert set(_multiline_output(outputs, "pr_lines").splitlines()) == {
        f"- {PR_FIXTURES[index]['url']} (branch {PR_FIXTURES[index]['headRefName']})"
        for index in (0, 6)
    }
    assert _multiline_output(outputs, "pr_reuse") == ""
    assert "selected_number=" not in outputs


def test_open_pr_matcher_lists_all_matching_prs_without_selecting_one():
    result, outputs, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={"GH_PR_JSON_BY_REPO": json.dumps({GITHUB_REPOSITORY: PR_FIXTURES})},
    )
    assert result.returncode == 0, result.stderr
    assert set(_multiline_output(outputs, "pr_lines").splitlines()) == {
        f"- {PR_FIXTURES[index]['url']} (branch {PR_FIXTURES[index]['headRefName']})"
        for index in (0, 1, 3, 4, 6, 7, 9)
    }
    assert "selected_number=" not in outputs
    assert _multiline_output(outputs, "pr_reuse") == ""
    assert "pr list" in calls and f"-R {GITHUB_REPOSITORY}" in calls


def test_open_pr_matcher_records_lookup_failure_without_claiming_no_prs():
    result, outputs, calls = _run(_step_body("Find open PRs for the target issue"), gh_status=1)
    assert result.returncode == 0, result.stderr
    assert "lookup_failed=true" in outputs.splitlines()
    assert "could not read the body of issue #99" in result.stdout
    assert "No open PRs found" not in result.stdout
    assert "selected_repository=" not in outputs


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
    assert "lookup_failed=true" in outputs


def test_outsider_match_is_injected_but_never_reused():
    outsider = _pr(42, "issue-99-outsider", "fix outsider")
    outsider["url"] = "https://github.com/example/upstream/pull/42"
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_ISSUE_BODY": "Track example/upstream#99",
            "GH_PR_JSON_BY_REPO": json.dumps({"example/upstream": [outsider]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert outsider["url"] in _multiline_output(outputs, "pr_lines")
    assert _multiline_output(outputs, "pr_reuse") == ""
    assert "selected_repository=" not in outputs


def test_outsider_upstream_is_rejected_when_it_is_the_target_repository():
    outsider = _pr(42, "issue-99-outsider", "fix outsider")
    outsider["url"] = "https://github.com/example/target-repo/pull/42"
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GITHUB_REPOSITORY": "example/target-repo",
            "GH_ISSUE_BODY": "Track example/target-repo#99",
            "GH_PR_JSON_BY_REPO": json.dumps({"example/target-repo": [outsider]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert outsider["url"] in _multiline_output(outputs, "pr_lines")
    assert _multiline_output(outputs, "pr_reuse") == ""
    assert "selected_repository=" not in outputs


def test_checkout_rejects_outsider_upstream():
    result, _, _ = _run(
        _step_body("Check out selected open PR"),
        extra_env={
            "GITHUB_REPOSITORY": "example/target-repo",
            "SELECTED_REPOSITORY": "example/target-repo",
            "SELECTED_HEAD": "issue-99-outsider",
        },
    )
    assert result.returncode != 0
    assert "Refusing to check out outsider upstream" in result.stderr


def test_checkout_accepts_derived_bacluc_agent_fork_for_outsider_target():
    result, _, calls = _run(
        _step_body("Check out selected open PR"),
        extra_env={
            "GITHUB_REPOSITORY": "example/target-repo",
            "SELECTED_REPOSITORY": "bacluc-agent/target-repo",
            "SELECTED_HEAD": "issue-99-fork",
        },
        fake_git=True,
    )
    assert result.returncode == 0, result.stderr
    assert "fetch --no-tags origin issue-99-fork" in calls
    assert "checkout -B issue-99-fork FETCH_HEAD" in calls


def test_allowed_match_wins_over_outsider_match():
    allowed = _pr(43, "issue-99-allowed", "fix allowed")
    allowed["url"] = f"https://github.com/{GITHUB_REPOSITORY}/pull/43"
    outsider = _pr(44, "issue-99-outsider", "fix outsider")
    outsider["url"] = "https://github.com/example/upstream/pull/44"
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_ISSUE_BODY": "Track example/upstream#99 and bacluc-agent/repo#99",
            "GH_PR_JSON_BY_REPO": json.dumps(
                {
                    GITHUB_REPOSITORY: [allowed],
                    "example/upstream": [outsider],
                }
            ),
        },
    )
    assert result.returncode == 0, result.stderr
    assert f"selected_repository={GITHUB_REPOSITORY}" in outputs
    assert "selected_head=issue-99-allowed" in outputs


def test_issue_repository_match_is_informational_and_cannot_be_reused():
    issue_repo_pr = _pr(43, "issue-99-todo", "fix in issue repository")
    issue_repo_pr["url"] = f"https://github.com/{ISSUE_REPOSITORY}/pull/43"
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={"GH_PR_JSON_BY_REPO": json.dumps({ISSUE_REPOSITORY: [issue_repo_pr]})},
    )
    assert result.returncode == 0, result.stderr
    assert issue_repo_pr["url"] in _multiline_output(outputs, "pr_lines")
    assert _multiline_output(outputs, "pr_reuse") == ""
    assert "selected_repository=" not in outputs


def test_lookup_failure_disables_approved_selection_after_partial_matches():
    approved = _pr(43, "issue-99-approved", "fix approved")
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GH_ISSUE_BODY": "Also inspect example/unreadable#99",
            "GH_REPO_VIEW_FAIL": "example/unreadable",
            "GH_PR_JSON_BY_REPO": json.dumps({GITHUB_REPOSITORY: [approved]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert approved["url"] in _multiline_output(outputs, "pr_lines")
    assert "lookup_failed=true" in outputs
    assert "selected_repository=" not in outputs
    assert _multiline_output(outputs, "pr_reuse") == ""


def test_approved_bacluc_agent_fork_can_be_reused_for_outsider_target():
    fork = "bacluc-agent/target-repo"
    fork_pr = _pr(43, "issue-99-fork", "fix fork")
    fork_pr["url"] = f"https://github.com/{fork}/pull/43"
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={
            "GITHUB_REPOSITORY": "example/target-repo",
            "GH_ISSUE_BODY": f"Track {fork}#99",
            "GH_PR_JSON_BY_REPO": json.dumps({fork: [fork_pr]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert f"selected_repository={fork}" in outputs
    assert "selected_head=issue-99-fork" in outputs


def test_open_pr_matcher_caps_repository_scan_at_twenty():
    repos = {f"example/repo-{index}": [] for index in range(25)}
    body = " ".join(f"example/repo-{index}#99" for index in range(25))
    result, _, calls = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={"GH_ISSUE_BODY": body, "GH_PR_JSON_BY_REPO": json.dumps(repos)},
    )
    assert result.returncode == 0, result.stderr
    assert len([line for line in calls.splitlines() if line.startswith("repo view ")]) <= 20


def test_malformed_branch_metadata_is_ignored():
    malformed = _pr(45, "bad branch\ninjection", "bad")
    result, outputs, _ = _run(
        _step_body("Find open PRs for the target issue"),
        extra_env={"GH_PR_JSON_BY_REPO": json.dumps({GITHUB_REPOSITORY: [malformed]})},
    )
    assert result.returncode == 0, result.stderr
    assert _multiline_output(outputs, "pr_lines") == ""
    assert "lookup_failed=true" in outputs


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


def test_prompt_does_not_delegate_open_pr_lookup_to_the_coordinator():
    result, _, _ = _run(
        _prompt_assembly_fragment(),
        extra_env={"MODEL": "M", "PROMPT": "TASK", "OPEN_PRS": "", "PR_LOOKUP_FAILED": "true"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "model: M \nTASK\n\nREPORTING-BLOCK"
    assert "Check for an existing pull request before opening one." not in result.stdout


def test_claim_requires_successful_canonical_progress_step():
    workflow = OPENCODE_WORKFLOW.read_text()
    claim = _step_block("Claim the issue for this run")
    assert "steps.run-start-comment.outcome == 'success'" in claim
    assert "steps.open_prs.outputs.lookup_failed != 'true'" in _step_block("Run coordinator")
    assert "continue-on-error: true" not in _step_block("Ensure progress comment")


def test_release_removes_the_claim_and_fails_open():
    body = _step_body("Release the issue claim")
    result, _, calls = _run(body, extra_env={"GH_ISSUE_LABELS": "agent-running-12345"})
    assert result.returncode == 0, result.stderr
    assert "--remove-label agent-running-12345" in calls
    assert "Released the agent-running-12345 claim on #99." in result.stdout

    result, _, calls = _run(body, gh_status=1, extra_env={"GH_ISSUE_LABELS": "agent-running-12345"})
    assert result.returncode == 0, result.stderr
    assert "--remove-label agent-running-12345" in calls
    assert "--remove-label agent-running-67890" not in calls
    assert "Attempted to release agent-running-12345 after label lookup failed." in result.stdout


def test_release_does_not_remove_a_concurrent_run_claim():
    result, _, calls = _run(
        _step_body("Release the issue claim"),
        extra_env={"EXISTING_CLAIM_LABEL": "agent-running-67890", "GH_ISSUE_LABELS": "agent-running-12345\nagent-running-67890"},
    )
    assert result.returncode == 0, result.stderr
    assert "--remove-label agent-running-12345" in calls
    assert "--remove-label agent-running-67890" not in calls
