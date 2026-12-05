"""Tests for model_cache_mark_failed.sh: gh is faked with a shim on PATH that records calls."""

import json
import os
import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent / "model_cache_mark_failed.sh"

CHECKED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

GH_SHIM = """#!/usr/bin/env bash
set -u
{
  echo CALL
  echo "$#"
  for arg in "$@"; do printf '%s\\0' "$arg"; done
  echo
} >> "$GH_CALLS"
if [[ "$1" == issue && "$2" == view ]]; then
  if [[ "${GH_VIEW_FAIL:-0}" == 1 ]]; then echo 'view boom' >&2; exit 1; fi
  printf '%s' "$GH_CACHE_BODY"
  exit 0
fi
if [[ "$1" == issue && "$2" == edit ]]; then
  if [[ "${GH_EDIT_FAIL:-0}" == 1 ]]; then echo 'edit boom' >&2; exit 1; fi
  exit 0
fi
echo "unexpected gh call: $*" >&2
exit 9
"""


def _parse_calls(text):
    calls = []
    for chunk in text.split("CALL\n")[1:]:
        count, _, rest = chunk.partition("\n")
        calls.append(rest.split("\0")[: int(count)])
    return calls


def _edit_body(calls):
    for args in calls:
        if args[:2] == ["issue", "edit"]:
            return json.loads(args[args.index("--body") + 1])
    raise AssertionError(f"no gh issue edit call in {calls}")


def run_script(tmp_path, *, cache_body, model, reason=None, provider=None, view_fail=False, edit_fail=False):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "gh"
    shim.write_text(GH_SHIM)
    shim.chmod(0o755)
    calls_file = tmp_path / "calls"
    calls_file.write_text("")
    env = dict(
        os.environ,
        PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        MODEL=model,
        CACHE_ISSUE="42",
        ISSUE_REPOSITORY="owner/repo",
        GITHUB_TOKEN="token",
        GH_CALLS=str(calls_file),
        GH_CACHE_BODY=cache_body,
        GH_VIEW_FAIL="1" if view_fail else "0",
        GH_EDIT_FAIL="1" if edit_fail else "0",
    )
    if reason is not None:
        env["REASON"] = reason
    if provider is not None:
        env["PROVIDER"] = provider
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    return result, _parse_calls(calls_file.read_text())


CACHE = json.dumps(
    {
        "openrouter/a": {"ok": True, "checked": "2026-01-01T00:00:00Z"},
        "openrouter/b": {"ok": True, "checked": "2026-01-01T00:00:00Z"},
        "opencode/x": {"ok": True, "checked": "2026-01-01T00:00:00Z"},
    }
)


def test_auth_reason_marks_whole_provider_and_leaves_others(tmp_path):
    result, calls = run_script(tmp_path, cache_body=CACHE, model="openrouter/a", reason="auth", provider="openrouter")

    assert result.returncode == 0, result.stderr
    body = _edit_body(calls)
    for key in ("openrouter/a", "openrouter/b"):
        assert body[key]["ok"] is False
        assert CHECKED_RE.match(body[key]["checked"])
    assert body["opencode/x"] == {"ok": True, "checked": "2026-01-01T00:00:00Z"}


def test_balance_reason_marks_whole_provider(tmp_path):
    result, calls = run_script(tmp_path, cache_body=CACHE, model="openrouter/a", reason="balance", provider="openrouter")

    assert result.returncode == 0, result.stderr
    body = _edit_body(calls)
    assert [key for key, entry in body.items() if entry["ok"] is False] == ["openrouter/a", "openrouter/b"]
    assert all(CHECKED_RE.match(body[key]["checked"]) for key in ("openrouter/a", "openrouter/b"))


def test_empty_reason_appends_model_key(tmp_path):
    result, calls = run_script(tmp_path, cache_body=CACHE, model="opencode/big-pickle", reason="", provider="opencode")

    assert result.returncode == 0, result.stderr
    body = _edit_body(calls)
    assert body["opencode/big-pickle"]["ok"] is False
    assert CHECKED_RE.match(body["opencode/big-pickle"]["checked"])
    assert body["openrouter/a"] == {"ok": True, "checked": "2026-01-01T00:00:00Z"}
    assert body["opencode/x"] == {"ok": True, "checked": "2026-01-01T00:00:00Z"}


def test_model_key_is_overwritten_on_append(tmp_path):
    result, calls = run_script(tmp_path, cache_body=CACHE, model="openrouter/a", reason="")

    assert result.returncode == 0, result.stderr
    body = _edit_body(calls)
    assert body["openrouter/a"]["ok"] is False
    assert CHECKED_RE.match(body["openrouter/a"]["checked"])


def test_view_failure_falls_back_to_empty_cache(tmp_path):
    result, calls = run_script(tmp_path, cache_body="not json", model="provider/m", reason="", view_fail=True)

    assert result.returncode == 0, result.stderr
    body = _edit_body(calls)
    assert list(body) == ["provider/m"]
    assert body["provider/m"]["ok"] is False
    assert CHECKED_RE.match(body["provider/m"]["checked"])


def test_edit_failure_is_tolerated(tmp_path):
    result, _ = run_script(tmp_path, cache_body=CACHE, model="provider/m", reason="", edit_fail=True)

    assert result.returncode == 0


def test_cache_issue_and_repo_are_passed_to_gh(tmp_path):
    _, calls = run_script(tmp_path, cache_body="{}", model="provider/m", reason="")

    view, edit = calls
    assert view[:5] == ["issue", "view", "42", "-R", "owner/repo"]
    assert edit[:5] == ["issue", "edit", "42", "-R", "owner/repo"]
    assert edit[5] == "--body"


def test_workflows_delegate_to_shared_script():
    workflows = Path(__file__).parents[1] / ".github/workflows"
    for name in ("hourly-issue.yml", "opencode.yml"):
        content = (workflows / name).read_text()
        assert "model_cache_mark_failed.sh" in content
        assert "with_entries" not in content
