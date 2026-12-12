from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

CANONICAL_RULE = "Never decline a reviewer-requested change as too complicated or infeasible. Make the best implementation attempt first, then outline the shortcomings of that attempt in the single `<!-- agent-progress -->` progress comment or the PR reply: what was implemented, what could not be implemented, and what limitations remain."


GUIDANCE_FILES = (
    ROOT / "scripts/progress-reporting.txt",
    ROOT / ".github/workflows/review-fixes.yml",
    ROOT / ".opencode/agent/issue-selector.md",
)


def test_review_fix_guidance_contains_canonical_rule():
    required_fragments = (
        "Never decline a reviewer-requested change as too complicated or infeasible",
        "best implementation attempt",
        "shortcomings of that attempt",
        "progress comment or the PR reply",
    )
    for path in GUIDANCE_FILES:
        text = path.read_text(encoding="utf-8")
        assert CANONICAL_RULE in text
        for fragment in required_fragments:
            assert fragment in text


def test_progress_reporting_contract_is_preserved():
    text = (ROOT / "scripts/progress-reporting.txt").read_text(encoding="utf-8")
    assert "<!-- agent-progress -->" in text
    assert "state it plainly and continue while progress remains possible" in text
    for heading in (
        "### Management summary",
        "### Design decisions",
        "### Open PR",
        "### Verification evidence",
        "### Action runs",
    ):
        assert text.count(heading) == 1


def test_review_fixes_contract_is_preserved():
    text = (ROOT / ".github/workflows/review-fixes.yml").read_text(encoding="utf-8")
    assert "OVERRIDE_PROMPT" in text
    assert "<!-- agent-progress -->" in text


def test_issue_selector_review_feedback_section_is_preserved():
    text = (ROOT / ".opencode/agent/issue-selector.md").read_text(encoding="utf-8")
    assert "## Handling Review Feedback" in text
