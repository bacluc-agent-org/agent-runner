from pathlib import Path


MANAGER = Path(__file__).parents[1] / ".opencode/agent/kanban-manager.md"


def test_unfinished_pull_requests_stay_out_of_human_review():
    text = MANAGER.read_text(encoding="utf-8")

    assert (
        "An open pull request with failing or missing checks, merge conflicts, "
        "unanswered review comments, or an unfinished agent run is not ready for "
        "human review; leave the issue and its pull-request item in their current "
        "work status and record the exact blocker instead."
    ) in text
    assert (
        "Never move an issue to `human review` solely because an open pull request "
        "blocks dispatch."
    ) in text
