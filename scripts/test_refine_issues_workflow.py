import json
import os
import re
import shlex
import subprocess
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/refine-issues.yml"
CANDIDATE_START = 'candidates="$RUNNER_TEMP/candidate-numbers.txt"'
CANDIDATE_END = 'mv "$RUNNER_TEMP/dedup-candidates.txt" "$candidates"'
SEARCH_START = 'if ! gh api "search/issues?q=repo:${ISSUE_REPOSITORY}+is:open+is:issue+-label:agent-refined'
REFINED_SEARCH_START = 'if ! gh api --paginate --slurp "search/issues?q=repo:${ISSUE_REPOSITORY}+is:open+is:issue+label:agent-refined'
REFINE_STEP_START = "set -Eeuo pipefail"
REFINE_STEP_END = "(( refined > 0 )) || exit 1"

FAKE_GH = r"""#!/usr/bin/env bash
set -Eeuo pipefail
printf '%s\n' "$*" >> "$GH_LOG"

if [[ "${1:-}" == "api" ]]; then
  shift
  jq_filter=""
  url=""
  while (($#)); do
    case "$1" in
      --jq) jq_filter="$2"; shift 2 ;;
      --paginate|--slurp) shift ;;
      -*) shift ;;
      *) url="$1"; shift ;;
    esac
  done
  if [[ -n "${GH_FAIL_SEARCH:-}" && "$url" == *"search/issues"* && "$url" != *"sort:updated-desc"* ]]; then
    printf 'search failed\n' >&2
    exit 1
  fi
  if [[ -n "${GH_FAIL_REFINED_SEARCH:-}" && "$url" == *"sort:updated-desc"* ]]; then
    printf 'refined search failed\n' >&2
    exit 1
  fi
  if [[ "$url" == *"search/issues"* ]]; then
    if [[ "$url" == *"sort:created-asc"* ]]; then
      fixture="$GH_FIXTURES/unrefined-search.json"
      if [[ -n "$jq_filter" ]]; then
        jq -r "$jq_filter" "$fixture"
      else
        cat "$fixture"
      fi
      exit 0
    else
      if [[ -n "${GH_REFINED_PAGES_JSON:-}" ]]; then
        printf '%s\n' "$GH_REFINED_PAGES_JSON"
        exit 0
      fi
      fixture="$GH_FIXTURES/refined-search.json"
      if [[ " $* " == *" --slurp "* || "$url" == *"per_page=100"* ]]; then
        jq -s '.' "$fixture"
      elif [[ -n "$jq_filter" ]]; then
        jq -r "$jq_filter" "$fixture"
      else
        cat "$fixture"
      fi
      exit 0
    fi
  elif [[ "$url" =~ /issues/([0-9]+)/comments ]]; then
    if [[ ",${GH_FAIL_COMMENTS:-}," == *",${BASH_REMATCH[1]},"* ]]; then
      printf 'comments failed\n' >&2
      exit 1
    fi
    fixture="$GH_FIXTURES/comments-${BASH_REMATCH[1]}.json"
  elif [[ "$url" =~ /issues/([0-9]+)/events ]]; then
    fixture="$GH_FIXTURES/events-${BASH_REMATCH[1]}.json"
  else
    printf 'unexpected api url: %s\n' "$url" >&2
    exit 1
  fi
  if [[ -n "$jq_filter" ]]; then
    jq -r "$jq_filter" "$fixture"
  else
    cat "$fixture"
  fi
  exit 0
fi

if [[ "${1:-}" == "issue" ]]; then
  shift
  command="${1:-}"
  shift || true
  if [[ "$command" == "view" ]]; then
    number="$1"
    shift || true
    if [[ ",${GH_FAIL_BODY_VIEW:-}," == *",${number},"* && " $* " == *" --json body "* ]]; then
      printf 'body view failed\n' >&2
      exit 1
    fi
    jq_filter=""
    while (($#)); do
      case "$1" in
        --jq) jq_filter="$2"; shift 2 ;;
        *) shift ;;
      esac
    done
    fixture="$GH_FIXTURES/issue-${number}.json"
    if [[ -n "$jq_filter" ]]; then
      jq -r "$jq_filter" "$fixture"
    else
      cat "$fixture"
    fi
    exit 0
  fi
  if [[ "$command" == "edit" ]]; then
    if [[ -n "${GH_FAIL_LABEL_ADD:-}" && " $* " == *" --add-label "* ]]; then
      printf 'label add failed\n' >&2
      exit 1
    fi
    exit 0
  fi
fi

if [[ "${1:-}" == "label" ]]; then
  if [[ -n "${GH_FAIL_LABEL_CREATE:-}" && "${2:-}" == "create" ]]; then
    printf 'label create failed\n' >&2
    exit 1
  fi
  exit 0
fi

printf 'unexpected gh invocation: %s\n' "$*" >&2
exit 1
"""

FAKE_OPENCODE = r"""#!/usr/bin/env bash
digest="$(printf '%s' "$*" | sed -n 's/.*<!-- agent-feedback: \([0-9a-f]*\) -->.*/\1/p')"
printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n'
if [[ -n "$digest" ]]; then
  printf '\n<!-- agent-feedback: %s -->\n' "$digest"
fi
"""

FAKE_OPENCODE_DRAINING_STDIN = r"""#!/usr/bin/env bash
cat >/dev/null
printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n'
"""


def extract_block(start_text, end_text):
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == start_text)
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == end_text)
    return "\n".join(lines[start : end + 1])


def extract_if_block(start_text):
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith(start_text))
    depth = 0
    seen = False
    for index in range(start, len(lines)):
        stripped = lines[index].strip()
        if re.match(r"^if\b", stripped):
            depth += 1
            seen = True
        elif re.match(r"^fi\b", stripped):
            depth -= 1
        if seen and depth == 0:
            return "\n".join(lines[start : index + 1])
    raise AssertionError(f"unterminated block starting with {start_text!r}")


def candidate_block():
    return extract_block(CANDIDATE_START, CANDIDATE_END)


def marker_strip_block():
    return extract_if_block("prior_refinement=false")


def success_block():
    return extract_if_block("if (( validation_status == 0 )); then")


def search_block():
    return extract_if_block(SEARCH_START)


def refined_search_block():
    return extract_if_block(REFINED_SEARCH_START)


def refine_step_block():
    return extract_block(REFINE_STEP_START, REFINE_STEP_END)


class WorkflowRun:
    def __init__(self, tmp_path, opencode_script=FAKE_OPENCODE):
        self.tmp_path = tmp_path
        self.fixtures = tmp_path / "fixtures"
        self.fixtures.mkdir()
        self.runner = tmp_path / "runner"
        self.runner.mkdir()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        opencode = bin_dir / "opencode"
        opencode.write_text(opencode_script)
        opencode.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GH_FIXTURES": str(self.fixtures),
            "GH_LOG": str(tmp_path / "gh.log"),
            "RUNNER_TEMP": str(self.runner),
            "ISSUE_REPOSITORY": "bacluc-agent/agent-todo",
            "GITHUB_TOKEN": "test-token",
            "OPENCODE_GO_API_KEY": "",
            "OPENCODE_GO_2_API_KEY": "",
            "OPENCODE_AUTH_CONTENT": "",
        }

    def write_json(self, name, value):
        (self.fixtures / name).write_text(json.dumps(value))

    def searches(self, unrefined=(), refined=()):
        self.write_json("unrefined-search.json", {"items": [{"number": n} for n in unrefined]})
        self.write_json("refined-search.json", {"items": [{"number": n} for n in refined]})

    def comments(self, number, comments):
        self.write_json(f"comments-{number}.json", [comments])

    def events(self, number, events):
        self.write_json(f"events-{number}.json", [events])

    def issue(self, number, body="", updated_at="2026-11-08T10:00:00Z"):
        self.write_json(f"issue-{number}.json", {"body": body, "updatedAt": updated_at})

    def run(
        self,
        script,
        fail_search=False,
        fail_refined_search=False,
        fail_comments=(),
        fail_body_view=(),
        fail_label_add=False,
        fail_label_create=False,
        available_models="opencode/big-pickle",
    ):
        env = dict(self.env)
        env["AVAILABLE_MODELS"] = available_models
        if fail_search:
            env["GH_FAIL_SEARCH"] = "1"
        if fail_refined_search:
            env["GH_FAIL_REFINED_SEARCH"] = "1"
        if fail_comments:
            env["GH_FAIL_COMMENTS"] = ",".join(str(number) for number in fail_comments)
        if fail_body_view:
            env["GH_FAIL_BODY_VIEW"] = ",".join(str(number) for number in fail_body_view)
        if fail_label_add:
            env["GH_FAIL_LABEL_ADD"] = "1"
        if fail_label_create:
            env["GH_FAIL_LABEL_CREATE"] = "1"
        return subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            cwd=WORKFLOW.parents[2],
        )

    def candidates(self):
        path = self.runner / "candidate-numbers.txt"
        return [line for line in path.read_text().splitlines() if line]


def comment(login, created_at, body, user_type="User"):
    return {
        "user": {"login": login, "type": user_type},
        "created_at": created_at,
        "body": body,
    }


def test_marker_is_appended_only_after_validation_succeeds(tmp_path):
    run = WorkflowRun(tmp_path)
    block = success_block()
    out = tmp_path / "out.txt"

    def run_success(validation_status):
        out.write_text("refined body\n")
        script = f"""
number=7
out={shlex.quote(str(out))}
refined=0
failed=0
validation_status={validation_status}
refined_marker_timestamp='2026-11-08T10:57:18Z'
while :; do
{block}
break
done
printf 'refined=%s failed=%s\\n' "$refined" "$failed"
"""
        return run.run(script)

    result = run_success(1)
    assert result.returncode == 0
    assert "refined=0 failed=0" in result.stdout
    assert "<!-- agent-refined:" not in out.read_text()

    result = run_success(0)
    assert result.returncode == 0
    assert "refined=1 failed=0" in result.stdout
    assert "<!-- agent-refined: 2026-11-08T10:57:18Z -->" in out.read_text()


def test_marker_line_is_stripped_before_the_prompt(tmp_path):
    run = WorkflowRun(tmp_path)
    block = marker_strip_block()

    marked = tmp_path / "marked-body.txt"
    marked.write_text("## Goal\nDo the thing\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    script = f"""
body="$(cat {shlex.quote(str(marked))})"
{block}
printf 'BEGIN\\n%s\\nEND\\n' "$body"
printf 'PRIOR=%s\\n' "$prior_refinement"
"""
    result = run.run(script)
    assert result.returncode == 0
    body = result.stdout.split("BEGIN\n", 1)[1].split("\nEND\n", 1)[0]
    assert body == "## Goal\nDo the thing"
    assert "agent-refined" not in body
    assert "PRIOR=true" in result.stdout

    plain = tmp_path / "plain-body.txt"
    original = "## Goal\nDo the thing\n\n## How to implement\nStep one"
    plain.write_text(original)
    script = f"""
body="$(cat {shlex.quote(str(plain))})"
{block}
printf 'BEGIN\\n%s\\nEND\\n' "$body"
printf 'PRIOR=%s\\n' "$prior_refinement"
"""
    result = run.run(script)
    assert result.returncode == 0
    body = result.stdout.split("BEGIN\n", 1)[1].split("\nEND\n", 1)[0]
    assert body == original
    assert "PRIOR=false" in result.stdout


def test_refined_issue_needs_a_newer_human_comment(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    run.comments(2, [comment("BacLuc", "2026-11-08T09:00:00Z", "old feedback")])

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == []

    run.comments(
        2,
        [
            comment("BacLuc", "2026-11-08T09:00:00Z", "old feedback"),
            comment("BacLuc", "2026-11-08T11:00:00Z", "new feedback"),
        ],
    )
    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["2"]
    kept = (run.runner / "comments-2.txt").read_text()
    assert "Author: BacLuc" in kept
    assert "new feedback" in kept
    assert "old feedback" in kept


def test_bot_and_progress_comments_never_qualify(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    bot_comments = [
        comment("some-bot", "2026-11-08T11:00:00Z", "bot feedback", user_type="Bot"),
        comment("bacluc-agent", "2026-11-08T12:00:00Z", "<!-- agent-progress -->\nstatus"),
        comment("bacluc-agent", "2026-11-08T12:30:00Z", "branch pushed"),
        comment("BacLuc", "2026-11-08T09:00:00Z", "old human feedback"),
    ]
    run.comments(2, bot_comments)

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == []
    assert not (run.runner / "comments-2.txt").exists()

    run.comments(
        2,
        [*bot_comments, comment("BacLuc", "2026-11-08T13:00:00Z", "new human feedback")],
    )
    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["2"]
    kept = (run.runner / "comments-2.txt").read_text()
    assert "new human feedback" in kept
    assert "bot feedback" not in kept
    assert "status" not in kept
    assert "branch pushed" not in kept


def test_searches_merge_and_deduplicate_candidates(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(unrefined=[1, 2], refined=[2, 3])
    run.comments(1, [])
    run.comments(2, [])
    run.issue(3, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    run.comments(3, [comment("BacLuc", "2026-11-08T11:00:00Z", "new feedback")])

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["1", "2", "3"]


def test_markerless_refined_issue_uses_the_label_event_fallback(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld body without a marker", updated_at="2026-11-09T12:00:00Z")
    run.comments(2, [comment("BacLuc", "2026-11-09T12:00:00Z", "new feedback")])
    run.events(
        2,
        [
            {
                "event": "labeled",
                "label": {"name": "agent-refined"},
                "created_at": "2026-11-08T10:57:18Z",
            }
        ],
    )

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["2"]


def test_issue_body_read_failure_skips_without_label_event_fallback(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld body without a marker")
    run.comments(2, [comment("BacLuc", "2026-11-09T12:00:00Z", "new feedback")])
    run.events(2, [])

    result = run.run(candidate_block(), fail_body_view=[2])

    assert result.returncode == 0, result.stderr
    assert run.candidates() == []
    assert "could not read refined body for #2; skipping" in result.stderr
    assert "/issues/2/events" not in (run.tmp_path / "gh.log").read_text()


def test_search_failure_fails_the_step_before_the_guard(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches()
    script = f"""
unrefined_json="$RUNNER_TEMP/unrefined-candidates.json"
{search_block()}
printf 'GUARD-REACHED\\n'
"""
    result = run.run(script, fail_search=True)
    assert result.returncode == 1
    assert "unrefined search failed" in result.stderr
    assert "GUARD-REACHED" not in result.stdout


def test_refined_search_failure_fails_before_the_guard(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches()
    script = f"""
unrefined_json="$RUNNER_TEMP/unrefined-candidates.json"
refined_json="$RUNNER_TEMP/refined-candidates.json"
{search_block()}
{refined_search_block()}
printf 'GUARD-REACHED\\n'
"""
    result = run.run(script, fail_refined_search=True)
    assert result.returncode == 1
    assert "refined search failed" in result.stderr
    assert "GUARD-REACHED" not in result.stdout


def test_comment_at_exactly_the_marker_time_does_not_qualify(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    run.comments(2, [comment("BacLuc", "2026-11-08T10:00:00Z", "same timestamp")])

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == []


def test_last_marker_timestamp_wins(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.issue(
        2,
        body=(
            "## Goal\nOld\n\n"
            "<!-- agent-refined: 2026-11-08T10:00:00Z -->\n"
            "<!-- agent-refined: 2026-11-08T12:00:00Z -->"
        ),
    )
    run.comments(2, [comment("BacLuc", "2026-11-08T11:00:00Z", "between markers")])
    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == []

    run.comments(2, [comment("BacLuc", "2026-11-08T13:00:00Z", "after both markers")])
    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["2"]
    assert "after both markers" in (run.runner / "comments-2.txt").read_text()


def test_unrefined_comment_fetch_failure_is_still_a_candidate(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(unrefined=[1])

    result = run.run(candidate_block(), fail_comments=[1])
    assert result.returncode == 0, result.stderr
    assert run.candidates() == ["1"]
    assert (run.runner / "comments-1.txt").read_text() == ""
    assert "treating it as having no comments" in result.stderr


def test_label_add_failure_is_counted_as_failed(tmp_path):
    run = WorkflowRun(tmp_path)
    block = success_block()
    out = tmp_path / "out.txt"
    out.write_text("refined body\n")
    script = f"""
number=7
out={shlex.quote(str(out))}
refined=0
failed=0
validation_status=0
refined_marker_timestamp='2026-11-08T10:57:18Z'
while :; do
{block}
break
done
printf 'refined=%s failed=%s\\n' "$refined" "$failed"
"""
    result = run.run(script, fail_label_add=True)
    assert result.returncode == 0
    assert "refined=0 failed=1" in result.stdout
    assert "refined and labeled" not in result.stdout
    assert "label add failed" in result.stderr


def test_label_create_failure_does_not_abort_the_refine_step(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(unrefined=[1])
    run.comments(1, [])
    run.write_json(
        "issue-1.json",
        {
            "title": "Vague issue",
            "body": "Make it better",
            "updatedAt": "2026-11-08T10:00:00Z",
        },
    )

    result = run.run(refine_step_block(), fail_label_create=True)
    assert result.returncode == 0, result.stderr
    assert "could not ensure the agent-refined label exists" in result.stdout
    assert "could not ensure the ready-for-implementation label exists" in result.stdout
    assert "Refinement complete: 1 refined, 0 failed." in result.stdout


def test_every_candidate_is_refined_when_opencode_drains_stdin(tmp_path):
    run = WorkflowRun(tmp_path, opencode_script=FAKE_OPENCODE_DRAINING_STDIN)
    run.searches(unrefined=[1, 2])
    run.comments(1, [])
    run.comments(2, [])
    for number in (1, 2):
        run.write_json(
            f"issue-{number}.json",
            {
                "title": f"Issue {number}",
                "body": "Make it better",
                "updatedAt": "2026-11-08T10:00:00Z",
            },
        )

    result = run.run(refine_step_block())
    assert result.returncode == 0, result.stderr
    assert "=== Refining issue #1 ===" in result.stdout
    assert "=== Refining issue #2 ===" in result.stdout
    assert "Refinement complete: 2 refined, 0 failed." in result.stdout


def test_prior_refinement_prompt_folds_new_reviewer_comments(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(refined=[2])
    run.write_json(
        "issue-2.json",
        {
            "title": "Already refined issue",
            "body": "## Goal\nOld goal\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->",
            "updatedAt": "2026-11-08T10:00:00Z",
        },
    )
    run.comments(
        2,
        [
            comment("BacLuc", "2026-11-08T09:00:00Z", "stale pre-marker feedback"),
            comment("BacLuc", "2026-11-08T11:00:00Z", "fold this reviewer feedback"),
        ],
    )

    result = run.run(refine_step_block())
    assert result.returncode == 0, result.stderr
    assert "Refinement complete: 1 refined, 0 failed." in result.stdout

    prompt = (run.runner / "refine-prompt.txt").read_text()
    assert (
        "Reviewer comments (feedback to fold into the Goal and steps; "
        "do not quote them wholesale):"
    ) in prompt
    assert "Author: BacLuc" in prompt
    assert "fold this reviewer feedback" in prompt
    assert "stale pre-marker feedback" in prompt
    assert (
        "This is a prior refinement; the newest comments are new feedback "
        "that must be reflected in the output."
    ) in prompt


def test_refined_discovery_is_not_limited_to_first_window(tmp_path):
    run = WorkflowRun(tmp_path)
    run.searches(unrefined=[])
    # Simulate two pages: qualifying issue appears only on second page.
    pages = [
        {"items": [{"number": n} for n in range(1, 11)]},
        {"items": [{"number": 42}]},
    ]
    run.env["GH_REFINED_PAGES_JSON"] = json.dumps(pages)
    run.issue(42, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    run.comments(42, [comment("BacLuc", "2026-11-08T11:00:00Z", "new feedback")])

    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    assert "42" in run.candidates()


def test_marker_timestamp_is_snapshotted_before_collection():
    content = WORKFLOW.read_text()
    assignment = 'refined_marker_timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"'
    assert assignment in content
    assert content.index(assignment) < content.index(CANDIDATE_START)
    assert '"$refined_marker_timestamp"' in content
    assert '<!-- agent-refined: %s -->' in content


def refined_feedback_run(tmp_path, opencode_script):
    run = WorkflowRun(tmp_path, opencode_script=opencode_script)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld\n\n<!-- agent-refined: 2026-11-08T10:00:00Z -->")
    run.comments(2, [comment("BacLuc", "2026-11-08T11:00:00Z", "new feedback")])
    return run


def markerless_feedback_run(tmp_path, opencode_script):
    run = WorkflowRun(tmp_path, opencode_script=opencode_script)
    run.searches(refined=[2])
    run.issue(2, body="## Goal\nOld\n\n## How to implement\nOld steps.\n")
    run.comments(2, [comment("BacLuc", "2026-11-08T11:00:00Z", "new feedback")])
    run.events(
        2,
        [
            {
                "event": "labeled",
                "label": {"name": "agent-refined"},
                "created_at": "2026-11-08T10:00:00Z",
            }
        ],
    )
    return run


ACKNOWLEDGING_OPENCODE = r'''#!/usr/bin/env bash
printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n\n<!-- agent-feedback: %s -->\n' "$FEEDBACK_DIGEST"
'''

PREAMBLE_WITH_DIGEST_OPENCODE = r'''#!/usr/bin/env bash
printf 'Here is the refined issue:\n\n## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n\n<!-- agent-feedback: %s -->\n' "$FEEDBACK_DIGEST"
'''

OMITTING_FEEDBACK_OPENCODE = r'''#!/usr/bin/env bash
printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n'
'''

RETRYING_OPENCODE = r'''#!/usr/bin/env bash
attempt_file="$RUNNER_TEMP/attempt"
if [[ -f "$attempt_file" ]]; then attempt="$(cat "$attempt_file")"; fi
attempt=$((attempt + 1))
printf '%s\n' "$attempt" > "$attempt_file"
if ((attempt == 1)); then
  printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n'
else
  printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n\n<!-- agent-feedback: %s -->\n' "$FEEDBACK_DIGEST"
fi
'''

FAILING_OPENCODE = r'''#!/usr/bin/env bash
printf '## Goal\nDo the thing.\n\n## How to implement\nChange the code.\n'
'''

INVOCATION_FAILURE_OPENCODE = r'''#!/usr/bin/env bash
exit 7
'''


def prepare_feedback_digest(run):
    result = run.run(candidate_block())
    assert result.returncode == 0, result.stderr
    canonical = json.dumps(
        [
            {
                "author": "BacLuc",
                "body": "new feedback",
                "created_at": "2026-11-08T11:00:00Z",
                "id": None,
            }
        ],
        separators=(",", ":"),
        sort_keys=True,
    )
    digest = subprocess.run(
        ["sha256sum"],
        input=f"{canonical}\n",
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()[0]
    run.env["FEEDBACK_DIGEST"] = digest


def test_refined_feedback_is_acknowledged_before_edit_and_label(tmp_path):
    run = refined_feedback_run(tmp_path, ACKNOWLEDGING_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 0, result.stderr
    assert "Refinement complete: 1 refined, 0 failed." in result.stdout
    assert "issue edit 2 --body-file" in (run.tmp_path / "gh.log").read_text()


def test_structurally_valid_output_omitting_feedback_is_retryable(tmp_path):
    run = refined_feedback_run(tmp_path, OMITTING_FEEDBACK_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 1
    assert "attempt 1 rejected: feedback_not_acknowledged" in result.stdout
    assert "attempt 2 rejected: feedback_not_acknowledged" in result.stdout
    assert "issue edit 2" not in (run.tmp_path / "gh.log").read_text()


def test_missing_feedback_marker_retries_then_succeeds(tmp_path):
    run = refined_feedback_run(tmp_path, RETRYING_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 0, result.stderr
    assert "attempt 1 rejected: feedback_not_acknowledged" in result.stdout
    assert "Refinement complete: 1 refined, 0 failed." in result.stdout
    assert "issue edit 2 --body-file" in (run.tmp_path / "gh.log").read_text()


def test_both_feedback_acknowledgement_attempts_leave_issue_unchanged(tmp_path):
    run = refined_feedback_run(tmp_path, FAILING_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 1
    assert "Refinement complete: 0 refined, 1 failed." in result.stdout
    assert "issue edit 2" not in (run.tmp_path / "gh.log").read_text()


def test_markerless_feedback_omission_rejects_both_attempts(tmp_path):
    run = markerless_feedback_run(tmp_path, OMITTING_FEEDBACK_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 1
    assert "attempt 1 rejected: feedback_not_acknowledged" in result.stdout
    assert "attempt 2 rejected: feedback_not_acknowledged" in result.stdout
    assert "issue edit 2" not in (run.tmp_path / "gh.log").read_text()


def test_markerless_preamble_with_acknowledgement_rejects_both_attempts(tmp_path):
    run = markerless_feedback_run(tmp_path, PREAMBLE_WITH_DIGEST_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 1
    assert "attempt 1 rejected: preamble" in result.stdout
    assert "attempt 2 rejected: preamble" in result.stdout
    assert "issue edit 2" not in (run.tmp_path / "gh.log").read_text()


def test_invocation_failure_leaves_issue_unchanged(tmp_path):
    run = refined_feedback_run(tmp_path, INVOCATION_FAILURE_OPENCODE)
    prepare_feedback_digest(run)

    result = run.run(refine_step_block())

    assert result.returncode == 1
    assert "issue edit 2" not in (run.tmp_path / "gh.log").read_text()


def test_refinement_schedule_remains_every_four_hours():
    assert 'cron: "7 */4 * * *"' in WORKFLOW.read_text()
