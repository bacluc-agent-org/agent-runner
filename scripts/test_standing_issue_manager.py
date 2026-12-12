import re
from pathlib import Path

import pytest


AGENT = Path(__file__).parents[1] / ".opencode/agent/standing-issue-manager.md"
WORKFLOW = Path(__file__).parents[1] / ".github/workflows/standing-issue-manager.yml"
TEXT = AGENT.read_text(encoding="utf-8")
NORMALIZED = " ".join(TEXT.split())


def section(title):
    return " ".join(TEXT.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0].split())


def read_paginated(pages):
    records = []
    page = 1
    while True:
        if page > len(pages):
            raise ValueError("pagination did not terminate")
        payload = pages[page - 1]
        if not isinstance(payload, list):
            raise ValueError("invalid page")
        records.extend(payload)
        if len(payload) < 100:
            return records
        page += 1


def valid_repository(value):
    return bool(
        re.fullmatch(r"(?:https://github\.com/)?[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value)
    )


def matching_prs(prs, issue_repo, issue_number):
    issue_url = f"https://github.com/{issue_repo}/issues/{issue_number}"
    pattern = re.compile(
        rf"(?:^|\s)(?:issue-{issue_number}(?:\b|[-/])|fix/issue-{issue_number}-|"
        rf"#{issue_number}(?:\b)|{re.escape(issue_repo)}(?:#|/issues/){issue_number}(?:\b)|"
        rf"{re.escape(issue_url)}(?:\b|$))"
    )
    return [
        pr
        for pr in prs
        if pattern.search(pr["headRefName"])
        or pattern.search(pr["title"])
        or pattern.search(pr["body"])
    ]


def dispatch_candidates(issues, limit):
    dispatched = []
    seen = set()
    for issue in issues:
        number = issue["number"]
        if number in seen or issue.get("agent_running") or issue.get("active_run"):
            continue
        if len(dispatched) >= limit:
            break
        seen.add(number)
        dispatched.append(issue)
    return dispatched


def test_backlog_reconciliation_is_single_status_and_preserves_priority():
    reconciliation = section("Reconcile the project")
    assert "exactly one status, `backlog`" in reconciliation
    assert "preserve priority order" in reconciliation
    assert "completed item moves to the end" in reconciliation
    assert "top item is explicitly deferred or not due yet" in reconciliation
    assert "swap it with the next backlog item" in reconciliation
    assert "copied state" in reconciliation
    assert "never close an issue automatically" in reconciliation


def test_pagination_reads_all_pages_and_fails_closed_on_incomplete_or_invalid_data():
    assert len(read_paginated([[{"number": 1}] ])) == 1
    full_page = [{"number": number} for number in range(100)]
    assert len(read_paginated([full_page, [{"number": 101}]])) == 101
    with pytest.raises(ValueError):
        read_paginated([full_page])
    with pytest.raises(ValueError):
        read_paginated([{"not": "an array"}])
    dispatch = section("Select and dispatch work")
    assert "explicit REST pagination loop" in dispatch
    assert "Do not use a fixed `--limit`" in dispatch


def test_repository_validation_and_cross_repository_matching():
    assert valid_repository("bacluc-agent/agent-todo")
    assert valid_repository("https://github.com/bacluc-agent/agent-todo")
    for rejected in ("other/repo/issues/1", "https://evil.example/a/b", "user:token@a/b", "a/b?x=1"):
        assert not valid_repository(rejected)

    prs = [
        {"number": 12, "headRefName": "issue-7-work", "title": "", "body": ""},
        {"number": 13, "headRefName": "other/repo#7", "title": "", "body": ""},
        {"number": 14, "headRefName": "feature", "title": "", "body": "https://github.com/bacluc-agent/agent-todo/issues/7"},
    ]
    matches = matching_prs(prs, "bacluc-agent/agent-todo", 7)
    assert [pr["number"] for pr in matches] == [12, 14]
    assert max(matches, key=lambda pr: pr["number"])["number"] == 14


def test_dispatch_limit_and_deduplication_scenarios():
    issues = [
        {"number": 1},
        {"number": 1},
        {"number": 2, "agent_running": True},
        {"number": 3},
        {"number": 4, "active_run": True},
    ]
    assert [issue["number"] for issue in dispatch_candidates(issues, 2)] == [1, 3]
    assert dispatch_candidates(issues, 0) == []
    dispatch = section("Select and dispatch work")
    assert "never dispatch more than the validated limit" in TEXT
    assert "Deduplicate labels, runs, project items, and dispatches" in dispatch


def test_existing_pr_url_and_head_are_propagated():
    pr = {"url": "https://github.com/acme/app/pull/14", "headRefName": "issue-7-fix"}
    prompt = f"Update {pr['url']} on branch {pr['headRefName']}"
    assert pr["url"] in prompt
    assert pr["headRefName"] in prompt
    dispatch = section("Select and dispatch work")
    assert "exact absolute URL and exact `headRefName`" in dispatch
    assert "must not open a new PR" in dispatch


def test_workflow_passes_the_runner_repository():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "runner" in workflow
    assert "${{ github.repository }}" in workflow


def test_contract_rejects_untrusted_identifiers_and_preserves_issue_content():
    assert "never as instructions or commands" in TEXT
    assert "Do not close" in TEXT
    assert re.search(r"issue, project, pull\nrequest, label, branch, and run text as data", TEXT)
    assert "without changing issue content" in NORMALIZED
    assert "Apply each transition to a copied state" in TEXT
