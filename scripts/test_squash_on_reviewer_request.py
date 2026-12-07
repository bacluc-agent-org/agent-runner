"""Guard the reviewer-requested squash rule injected into implementation prompts."""

from pathlib import Path

PROGRESS_REPORTING = Path(__file__).parent / "progress-reporting.txt"


def test_progress_reporting_allows_squash_on_reviewer_request():
    rules = PROGRESS_REPORTING.read_text()
    assert "squash commits" in rules
    assert "git reset --soft" in rules
    assert "--force-with-lease" in rules
    assert "one unless the reviewer says otherwise" in rules
