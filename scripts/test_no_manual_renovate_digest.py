"""Guard the Renovate-managed value rule injected into implementation prompts."""

from pathlib import Path

PROGRESS_REPORTING = Path(__file__).parent / "progress-reporting.txt"


def test_progress_reporting_forbids_manual_renovate_digest():
    rules = PROGRESS_REPORTING.read_text()
    assert "Renovate-managed" in rules
    assert "never manually change" in rules
    assert "let the Renovate PR" in rules
