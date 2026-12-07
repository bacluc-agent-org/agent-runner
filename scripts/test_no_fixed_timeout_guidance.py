"""Guard the canonical no-fixed-timeout rule in every prompt that writes tests.

AGENTS.md, scripts/progress-reporting.txt (injected into every coordinator
prompt by opencode.yml), the review-fixes default prompt and the issue-selector
agent all carry the rule verbatim on one physical line, so an agent told to
"wait for something" cannot answer by adding a timeout.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FILES = [
    "AGENTS.md",
    "scripts/progress-reporting.txt",
    ".github/workflows/review-fixes.yml",
    ".opencode/agent/issue-selector.md",
]

SUBSTRINGS = [
    "Never wait with a fixed timeout",
    "Wait for the concrete condition or event",
    "hides the real missing signal",
]


def test_no_fixed_timeout_rule_present():
    for rel_path in FILES:
        text = (ROOT / rel_path).read_text()
        for substring in SUBSTRINGS:
            assert substring in text, f"{rel_path} lost the no-fixed-timeout rule"
