import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
REVIEW_FIXES_WORKFLOW = ROOT / ".github/workflows/review-fixes.yml"
OPENCODE_WORKFLOW = ROOT / ".github/workflows/opencode.yml"
TARGET_REPOSITORY = "bacluc-agent/agent-todo"


def _extract_issue_number(body):
    content = REVIEW_FIXES_WORKFLOW.read_text()
    start = content.index('            issue_number=""')
    end = content.index('            if [[ -n "${OVERRIDE_PROMPT:-}" ]]', start)
    fragment = content[start:end]
    result = subprocess.run(
        ["bash", "-Eeuo", "pipefail", "-c", fragment + 'printf "%s\\n" "$issue_number"'],
        cwd=ROOT,
        env={"ISSUE_REPOSITORY": TARGET_REPOSITORY, "body": body},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_issue_extraction_prefers_target_absolute_reference():
    assert _extract_issue_number(f"https://github.com/{TARGET_REPOSITORY}/issues/16") == "16"


def test_issue_extraction_rejects_target_absolute_identifier_collision():
    assert _extract_issue_number(f"https://github.com/{TARGET_REPOSITORY}/issues/16abc") == ""


def test_issue_extraction_rejects_embedded_absolute_reference():
    assert _extract_issue_number(f"evil/https://github.com/{TARGET_REPOSITORY}/issues/16") == ""


def test_issue_extraction_ignores_foreign_absolute_before_target():
    assert _extract_issue_number(
        f"https://github.com/other/repo/issues/4 and https://github.com/{TARGET_REPOSITORY}/issues/16"
    ) == "16"


def test_issue_extraction_accepts_target_shorthand():
    assert _extract_issue_number(f"tracked by {TARGET_REPOSITORY}#16") == "16"


def test_issue_extraction_rejects_target_shorthand_identifier_collision():
    assert _extract_issue_number(f"tracked by {TARGET_REPOSITORY}#16xyz") == ""


def test_issue_extraction_rejects_embedded_shorthand_reference():
    assert _extract_issue_number(f"foo/{TARGET_REPOSITORY}#16") == ""


def test_issue_extraction_does_not_collide_with_foreign_shorthand():
    assert _extract_issue_number(f"{TARGET_REPOSITORY}#16abc and other/repo#4") == ""


def test_issue_extraction_ignores_foreign_shorthand_only():
    assert _extract_issue_number("tracked by other/repo#4") == ""


def test_issue_extraction_preserves_no_reference_behavior():
    assert _extract_issue_number("no issue reference") == ""


def test_review_fixes_exposes_configured_issue_repository():
    content = REVIEW_FIXES_WORKFLOW.read_text()
    assert "ISSUE_REPOSITORY: ${{ vars.ISSUE_REPOSITORY || github.repository }}" in content


def test_opencode_issue_number_interface_is_unchanged():
    content = OPENCODE_WORKFLOW.read_text()
    review_fixes = REVIEW_FIXES_WORKFLOW.read_text()
    assert "      issue_number:" in content
    assert "issue_number:" in review_fixes


def _find_script():
    lines = REVIEW_FIXES_WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line == "        run: |") + 1
    script = []
    for line in lines[start:]:
        if line.startswith("  #") and not line.startswith("          "):
            break
        script.append(line[10:] if line.startswith("          ") else line)
    return "\n".join(script) + "\n"


def _run_find(mode, *, event="schedule", target_pr=""):
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        fake_gh = temp / "gh"
        fake_gh.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "mode = os.environ['GH_TEST_MODE']\n"
            "args = sys.argv[1:]\n"
            "if args and args[0] == 'api':\n"
            "    endpoint = next((arg for arg in args if arg.startswith('repos/')), '')\n"
            "    if '/pulls/' in endpoint:\n"
            "        if mode == 'view-fail': sys.exit(7)\n"
            "        print(json.dumps({'number': 152, 'title': 'Test', 'headRefName': 'branch', 'url': 'https://github.com/bacluc-agent-org/agent-runner/pull/152', 'body': ''}))\n"
            "        sys.exit(0)\n"
            "    if endpoint.endswith('/pulls'):\n"
            "        if mode == 'list-fail': sys.exit(8)\n"
            "        print('152') if mode == 'target' else None\n"
            "        sys.exit(0)\n"
            "    if mode == 'api-fail': sys.exit(9)\n"
            "    if mode == 'api-second-fail' and any('reviewed-by:bacluc-agent' in arg for arg in args): sys.exit(10)\n"
            "    if mode in ('target', 'view-fail'): print('bacluc-agent-org/agent-runner#152')\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['pr', 'list']:\n"
            "    sys.exit(1)\n"
            "if args[:2] == ['pr', 'view']:\n"
            "    sys.exit(1)\n"
            "raise SystemExit(1)\n"
        )
        fake_gh.chmod(0o755)
        output = temp / "output"
        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{temp}:{environment['PATH']}",
                "GH_TEST_MODE": mode,
                "GITHUB_OUTPUT": str(output),
                "RUNNER_TEMP": str(temp),
                "GITHUB_EVENT_NAME": event,
                "GITHUB_REPOSITORY": "bacluc-agent-org/agent-runner",
                "GITHUB_REF_NAME": "branch",
                "GITHUB_TOKEN": "test-token",
                "SEARCH_OWNER": "bacluc-agent",
                "ISSUE_REPOSITORY": TARGET_REPOSITORY,
                "TARGET_PR": target_pr,
                "OVERRIDE_PROMPT": "",
            }
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", _find_script()],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        return result, output.read_text() if output.exists() else ""


def test_target_selection_is_preserved_case_insensitively():
    result, output = _run_find("target", event="push")
    assert result.returncode == 0
    assert "count=1" in output
    assert "bacluc-agent-org/agent-runner#152" in output


def test_non_target_selection_keeps_no_match_noop():
    result, output = _run_find("target", target_pr="bacluc-agent-org/agent-runner#136")
    assert result.returncode == 0
    assert "count=0" in output


def test_successful_empty_search_keeps_noop():
    result, output = _run_find("empty")
    assert result.returncode == 0
    assert "count=0" in output


def test_failed_search_is_visible():
    result, _ = _run_find("api-fail")
    assert result.returncode != 0
    assert "gh api failed" in result.stderr


def test_failed_second_search_is_visible():
    result, _ = _run_find("api-second-fail")
    assert result.returncode != 0
    assert "gh api failed" in result.stderr


def test_failed_branch_lookup_is_visible():
    result, _ = _run_find("list-fail", event="push")
    assert result.returncode != 0
    assert "gh api failed while resolving the pushed branch." in result.stderr


def test_failed_pr_view_is_visible():
    result, _ = _run_find("view-fail")
    assert result.returncode != 0
    assert "gh api failed for bacluc-agent-org/agent-runner#152 while viewing the PR." in result.stderr
