"""Validate the confirm-problem-before-fix rule in progress-reporting.txt.

.github/workflows/opencode.yml injects this file into every coordinator
prompt, so the rule that agents must confirm a real problem before adding a
fix or guard must stay present.
"""

from pathlib import Path

TEXT = Path(__file__).parent / "progress-reporting.txt"


def test_progress_reporting_contains_confirm_problem_before_fix():
    content = TEXT.read_text()
    assert "confirm a real problem" in content
    assert "before adding a fix or guard" in content
    assert "progress comment or PR reply" in content
    assert "do not add the fix or guard" in content
