from pathlib import Path


ROOT = Path(__file__).parents[1]

RULE = "When a reviewer asks to remove a test, delete the named test; never rewrite it, substitute a different test, or argue to keep it; keep production code unchanged unless the review asks otherwise."


def test_reviewer_asks_remove_test_rule_present_in_all_three_guidance_surfaces():
    for relative_path in (
        "scripts/progress-reporting.txt",
        ".opencode/agent/issue-selector.md",
        ".github/workflows/review-fixes.yml",
    ):
        assert RULE in (ROOT / relative_path).read_text(), relative_path
