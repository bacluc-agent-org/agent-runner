from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

RULE = "When a reviewer asks for a change, make the requested change; if you disagree or see a risk, state the concern in a comment after making the change, but never refuse, ignore, or silently skip the request."


def test_reviewer_instruction_rule_present_in_all_three_guidance_surfaces():
    for relative_path in (
        "scripts/progress-reporting.txt",
        ".opencode/agent/issue-selector.md",
        ".github/workflows/review-fixes.yml",
    ):
        assert RULE in (ROOT / relative_path).read_text(), relative_path
