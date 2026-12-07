from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from selection_tiers import Candidate, is_standing, parse_branches, render_prompt, select_tier, tier

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/hourly-issue.yml"


def candidate(number=1, **values):
    defaults = dict(
        number=number,
        title="Issue",
        labels=[],
        created_at="2026-01-01T00:00:00Z",
        pr_state="none",
        pr_number=None,
        pr_last_commit_at=None,
        last_human_comment_at=None,
        attempts=0,
        recent_attempts=0,
        is_standing=False,
    )
    defaults.update(values)
    return Candidate(**defaults)


def test_branch_history_and_recent_repeat():
    branches = ["agent-run/330-37135909176", "issue-2-37135909177", "invalid"]
    assert parse_branches(branches) == [(2, 37135909177), (330, 37135909176)]
    assert not any(__import__("re").search(r"issue-[0-9]+", branch) for branch in branches[:1])
    assert tier(candidate(330, attempts=1)) == 2
    assert tier(candidate(9, attempts=3, recent_attempts=1)) == 3
    assert tier(candidate(76, title="Standing research", attempts=14, recent_attempts=1, is_standing=True)) == 3


def test_durable_attempt_label_counts_as_history_without_branch():
    import json
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from subprocess import run

    with TemporaryDirectory() as directory:
        candidates = Path(directory) / "candidates.json"
        branches = Path(directory) / "branches.txt"
        tail = Path(directory) / "tail.txt"
        candidates.write_text(json.dumps([{"number": 42, "labels": [{"name": "agent-attempted"}]}]))
        branches.write_text("")
        tail.write_text("Choose\n")
        result = run(["python3", "scripts/selection_tiers.py", "--candidates", str(candidates), "--branches", str(branches), "--tail-file", str(tail)], check=True, capture_output=True, text=True)
    assert "attempts for 42: 1" in result.stderr
    assert "Candidate tiers: 0=0 1=0 2=1 3=0" in result.stderr
    assert "[attempts: 1] [tier: 2]" in result.stdout


def test_tiers_cover_feedback_history_and_finished_work():
    assert tier(candidate(pr_state="open", pr_last_commit_at="2026-01-01T00:00:00Z", last_human_comment_at="2026-01-02T00:00:00Z")) == 0
    assert tier(candidate(pr_state="open")) == 3
    assert tier(candidate(pr_state="open", pr_last_commit_at="2026-01-02T00:00:00Z", last_human_comment_at="2026-01-01T00:00:00Z")) == 3
    assert tier(candidate(pr_state="open", pr_last_commit_at="2026-01-02T00:00:00Z", last_human_comment_at="2026-01-02T00:00:00Z")) == 3
    assert tier(candidate(pr_state="merged")) == 2
    assert tier(candidate(pr_state="closed")) == 2
    assert tier(candidate()) == 1
    assert is_standing("Standing project")
    assert is_standing("Some task", ["meta: standing"])


def test_select_best_available_and_render_only_that_tier():
    better, awaiting = candidate(2), candidate(3, pr_state="open")
    assert select_tier([awaiting, better]) == 1
    assert select_tier([awaiting]) == 3
    big = candidate(4)
    big.body = "x" * 3000
    big.labels = ["many", "labels"]
    assert tier(big) == tier(candidate(5))
    prompt = render_prompt([better, awaiting], 1, "Reply\nSELECTED_ISSUE: <number>")
    assert "2: Issue" in prompt and "3: Issue" not in prompt
    assert "[attempts: 0] [tier: 1]" in prompt
    assert "avoid" not in prompt.lower()
    assert prompt.rstrip().endswith("SELECTED_ISSUE: <number>")


def _enrichment_line():
    return next(
        line.strip()
        for line in WORKFLOW.read_text().splitlines()
        if line.strip().startswith("jq -nc --arg num") and "enrichment.jsonl" in line
    )


def _enrich(issue_ts, pr_ts):
    import json

    with TemporaryDirectory() as directory:
        script = (
            f"num=364; pr_info=none; issue_human_ts={issue_ts!r}; pr_human_ts={pr_ts!r}\n"
            f"RUNNER_TEMP={directory!r}\n"
            f"{_enrichment_line()}\n"
        )
        result = run(["bash", "-Eeuo", "pipefail", "-c", script], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return json.loads((Path(directory) / "enrichment.jsonl").read_text())["last_human_comment_at"]


def test_enrichment_counts_pr_review_feedback_and_never_yields_a_broken_timestamp():
    stamp = "2026-01-09T00:00:00Z"
    # PR review feedback counts even when the issue itself has none.
    assert _enrich("none", stamp) == stamp
    # Newer issue feedback still wins over older PR feedback.
    assert _enrich("2026-02-01T00:00:00Z", stamp) == "2026-02-01T00:00:00Z"
    # gh's empty-result sentinels and failed lookups degrade to JSON null, never a
    # non-timestamp string that would crash _newer()'s datetime.fromisoformat.
    for issue_ts, pr_ts in [("none", "none"), ("null", "none"), ("", ""), ("null", stamp)]:
        assert _enrich(issue_ts, pr_ts) == ("2026-01-09T00:00:00Z" if pr_ts == stamp else None)


def test_pr_lookup_variables_are_initialised_before_the_pr_feedback_lookup():
    content = WORKFLOW.read_text()
    assert content.index('pr_number=""') < content.index('gh pr view "$pr_number"')
    assert content.index('pr_repo=""') < content.index('gh pr view "$pr_number"')


def test_workflow_uses_latest_commit_and_created_at_when_pr_has_no_commits():
    content = WORKFLOW.read_text()
    assert 'repos/$repo/pulls?state=all&per_page=100&page=$page' in content
    assert '\\(.created_at)' in content and '\\(.updated_at)' in content
    assert "sort -t'|' -k4 -r" in content
    assert 'gh api --paginate --slurp "repos/$pr_repo/pulls/$pr_number/commits" | jq -er --arg fallback "$pr_created"' in content
    assert '''pr_last_commit="$(gh api --paginate --slurp "repos/$pr_repo/pulls/$pr_number/commits" | jq -er --arg fallback "$pr_created" '([.[][] | .commit.committer.date] | max) // $fallback')" || pr_last_commit="$pr_created"''' in content
    assert '([.[][] | .commit.committer.date] | max) // $fallback' in content
    assert 'pr_last_commit_at:(' in content
    assert 'map(select(test("^[0-9]")))|max // null' in content


def test_workflow_caps_repo_probes_after_filtering_noise():
    content = WORKFLOW.read_text()
    # Noise/path-like repos must not consume the probe cap before real repos.
    assert "if ! page1=\"$(gh api " in content
    assert "probed=$((probed + 1))" in content
    assert "(( probed < 20 )) || break" in content
    # The old pre-filter hard cap must not return.
    assert 'repo_list=("${repo_list[@]:0:20}")' not in content

    with TemporaryDirectory() as directory:
        script = r"""
set -Eeuo pipefail
RUNNER_TEMP="$1"
GITHUB_REPOSITORY="bacluc-agent-org/agent-runner"
ISSUE_REPOSITORY="bacluc-agent/agent-todo"
search_json="$RUNNER_TEMP/search.json"
cat > "$search_json" <<'JSON'
[{"number":1,"body":"see api/camps and also real/target-repo and noise/path tokens"}]
JSON
repo_list=("$GITHUB_REPOSITORY" "$ISSUE_REPOSITORY" bacluc/provision-machines bacluc-agent/ecamp3)
mapfile -t body_repos < <(jq -r '.[].body // ""' "$search_json" \
  | sed 's|https\?://[^/]*/||g; s|git@[^:]*:||g; s|github\.com/||g; s|\.git\b||g' \
  | grep -oE '[A-Za-z0-9][A-Za-z0-9-]{2,}/[A-Za-z0-9][A-Za-z0-9_.-]{1,}' \
  | grep -vE '^(github|www|http|https)\.com$' \
  | sort -u)
for repo in "${body_repos[@]}"; do
  case " ${repo_list[*]} " in
    *" $repo "*) ;;
    *) repo_list+=("$repo") ;;
  esac
done
# Add enough noise repos to exceed 20 total before the real target.
for i in $(seq 1 16); do repo_list+=("noise/repo-$i"); done
repo_list+=("real/target-repo")

pr_lookup_dir="$RUNNER_TEMP/pr-lookup"
mkdir -p "$pr_lookup_dir"
pr_jq='.[] | "\(.head.ref // "")|#\(.number)|\(.created_at)|\(.updated_at)|\(if .state == "closed" and .merged_at then "MERGED" elif .state == "closed" then "CLOSED" else "OPEN" end)|\(.title)"'
probed=0
for repo in "${repo_list[@]}"; do
  (( probed < 20 )) || break
  key="$(echo "$repo" | tr '/' '_')"
  if ! page1="$(gh api "repos/$repo/pulls?state=all&per_page=100&page=1" --jq "$pr_jq")"; then
    continue
  fi
  probed=$((probed + 1))
  {
    if [[ -n "$page1" ]]; then printf '%s\n' "$page1"; fi
  } | sort -t'|' -k4 -r > "$pr_lookup_dir/$key.lookup" || true
done
test -f "$pr_lookup_dir/real_target-repo.lookup"
printf 'probed=%s\n' "$probed"
"""
        fakebin = Path(directory) / "bin"
        fakebin.mkdir()
        gh = fakebin / "gh"
        gh.write_text(
            """#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "${1:-}" == "api" && "${2:-}" == repos/*/pulls* ]]; then
  repo="${2#repos/}"
  repo="${repo%%\\?*}"
  case "$repo" in
    noise/*|api/camps) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
    real/target-repo) echo 'agent-run/1-1|#99|2026-01-01T00:00:00Z|2026-01-01T00:00:00Z|OPEN|test' ; exit 0 ;;
    *) echo ''; exit 0 ;;
  esac
fi
echo "unexpected gh call: $*" >&2
exit 2
"""
        )
        gh.chmod(0o755)
        result = run(
            ["bash", "-c", script, "test", directory],
            capture_output=True,
            text=True,
            env={**__import__("os").environ, "PATH": f"{fakebin}:{__import__('os').environ['PATH']}"},
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "probed=" in result.stdout
        # The real target must have been probed despite 16+ noise repos before it.
        assert (Path(directory) / "pr-lookup" / "real_target-repo.lookup").exists()
