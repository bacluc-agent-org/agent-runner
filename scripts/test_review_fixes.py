import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
REVIEW_FIXES_WORKFLOW = ROOT / ".github/workflows/review-fixes.yml"
OPENCODE_WORKFLOW = ROOT / ".github/workflows/opencode.yml"
TARGET_REPOSITORY = "bacluc-agent/agent-todo"


def _extract_issue_number(body):
    content = REVIEW_FIXES_WORKFLOW.read_text()
    start = content.index('            issue_number=""')
    end = content.index('            pr_info=$(jq --arg prompt', start)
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
    assert _extract_issue_number(
        f"https://github.com/{TARGET_REPOSITORY}/issues/16"
    ) == "16"


def test_issue_extraction_rejects_target_absolute_identifier_collision():
    assert _extract_issue_number(
        f"https://github.com/{TARGET_REPOSITORY}/issues/16abc"
    ) == ""


def test_issue_extraction_rejects_embedded_absolute_reference():
    assert _extract_issue_number(
        f"evil/https://github.com/{TARGET_REPOSITORY}/issues/16"
    ) == ""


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
    assert _extract_issue_number(
        f"{TARGET_REPOSITORY}#16abc and other/repo#4"
    ) == ""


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
    assert "issue_number: ${{ fromJson(needs.find-prs.outputs.pr_metadata)[matrix.pr].issue_number }}" in review_fixes
