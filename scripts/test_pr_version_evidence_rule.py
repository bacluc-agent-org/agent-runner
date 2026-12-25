"""Guard the canonical PR version-evidence rule on every PR-authoring surface.

scripts/progress-reporting.txt is appended verbatim to every coordinator prompt
by opencode.yml; AGENTS.md is the instruction file agents read in this repo.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FILES = ["AGENTS.md", "scripts/progress-reporting.txt"]

RULE_PARTS = [
    "claims that a specific tool or service version is running",
    "exact version command and its full relevant output from that same running context",
    "at least one Playwright screenshot",
    "saved outside the repository",
    "gh ... --attach",
    "never ask the reviewer",
]


def test_version_evidence_rule_present_on_one_line():
    for rel_path in FILES:
        lines = (ROOT / rel_path).read_text(encoding="utf-8").splitlines()
        assert any(all(part in line for part in RULE_PARTS) for line in lines), (
            f"{rel_path} lost the PR version-evidence rule"
        )
