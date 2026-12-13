"""Validate the confirm-problem-before-fix rule in progress-reporting.txt.

.github/workflows/opencode.yml injects this file into every coordinator
prompt, so the rule that agents must confirm a real problem before adding a
fix or guard must stay present.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT = Path(__file__).parent / "progress-reporting.txt"


def test_progress_reporting_contains_confirm_problem_before_fix():
    content = TEXT.read_text()
    assert "confirm a real problem" in content
    assert "before adding a fix or guard" in content
    assert "progress comment or PR reply" in content
    assert "do not add the fix or guard" in content


def test_review_fixes_confirms_problem_before_adding_review_fixes():
    content = (ROOT / ".github/workflows/review-fixes.yml").read_text()
    assert "Any fix or guard added for review feedback must be justified by a confirmed real problem" in content
    assert "otherwise explain in the progress comment or PR reply why it is not added." in content


def test_issue_selector_confirms_problem_before_adding_review_fixes():
    content = (ROOT / ".opencode/agent/issue-selector.md").read_text()
    assert "confirm a real problem exists (reproduce it or cite concrete evidence)" in content
    assert "if none is confirmed, do not add it and explain why in the progress comment or PR reply." in content
