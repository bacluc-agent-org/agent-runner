"""Contract tests for the kanban manager agent definition."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KANBAN_AGENT = ROOT / ".opencode/agent/kanban-manager.md"


def read(path):
    return path.read_text()


def norm(path):
    return " ".join(read(path).split())


def test_kanban_ranking_factors():
    text = norm(KANBAN_AGENT)
    for factor in ("urgency", "expected value", "current state", "readiness", "age"):
        assert factor in text
    assert "deterministically" in text
    assert "normalized buckets" in text
    assert "issue-number tie-breaker" in text or ("issue number" in text and "tie-breaker" in text)
    assert "agent review" in text and "in progress" in text
    assert "ahead of dispatchable work" in text
    assert "human review" in text and "terminal" in text


def test_kanban_mutation_only_on_difference():
    text = norm(KANBAN_AGENT)
    assert "complete current sequence" in text
    assert "complete desired sequence" in text
    assert "element by element" in text
    assert "updateProjectV2ItemPosition" in text
    assert "only for items whose position changes" in text
    assert "re-read" in text
    assert "no mutation" in text


def test_kanban_fail_closed_ordering():
    text = norm(KANBAN_AGENT)
    assert "denied" in text and "errored" in text
    assert "outside" in text and "project-v2" in text
    assert "preserve the existing order" in text
    assert "without changing" in text and "default field" in text
    assert "never retry" in text
    assert "direct GraphQL" in text
    assert "alternate endpoints" in text
    assert "REST workarounds" in text


def test_kanban_status_transitions_stay_on_rest():
    text = norm(KANBAN_AGENT)
    assert "status transitions" in text
    assert "gh api" in text and "gh project" in text
    assert "guarded GraphQL path" in text
    assert "only to read order/priority and mutate positions" in text
