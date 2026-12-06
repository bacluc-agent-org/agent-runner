import json
import subprocess
import sys
from pathlib import Path

import reconcile_runner

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/opencode.yml"


def test_status_classification_prefers_exit_code_over_durable_evidence():
    assert reconcile_runner.classify(0, True) == "completed"
    assert reconcile_runner.classify(1, True) == "completed-with-warning"
    assert reconcile_runner.classify(1, False) == "genuine-failure"
    assert reconcile_runner.classify(124, True) == "timeout"
    assert reconcile_runner.classify(143, True) == "external-shutdown"
    assert reconcile_runner.classify(2, True) == "genuine-failure"


def test_initial_progress_comment_is_not_durable_evidence():
    assert not reconcile_runner.has_durable_evidence({"progress": True})
    assert not reconcile_runner.has_durable_evidence({
        "coordinator_started_at": "2026-01-01T00:00:00Z",
        "progress_updated_at": "2026-01-01T00:00:00Z",
        "progress_body": "<!-- agent-progress -->",
    })
    assert reconcile_runner.has_durable_evidence({
        "coordinator_started_at": "2026-01-01T00:00:00Z",
        "progress_updated_at": "2026-01-01T00:01:00Z",
        "progress_body": "Open PR: https://github.com/owner/repo/pull/1",
    })
    assert not reconcile_runner.has_durable_evidence({})


def test_reconcile_reuses_existing_branch_and_does_not_retry():
    result = reconcile_runner.reconcile(
        1,
        {
            "issue_number": 299,
            "run_id": 123,
            "repository": "owner/repo",
            "pr_records": [{"branch": "feature", "issue_number": 299, "run_id": 123, "repository": "owner/repo", "attribution": "issue"}],
        },
        "agent-run/299-123",
    )
    assert result == {
        "status": "completed-with-warning",
        "branch": "feature",
        "retry": False,
        "preserve": True,
    }


def test_unrelated_branches_and_prs_are_ignored():
    result = reconcile_runner.reconcile(
        1,
        {
            "issue_number": 299,
            "run_id": 123,
            "repository": "owner/repo",
            "work_records": [
                {"branch": "other-issue", "issue_number": 7, "run_id": 123, "repository": "owner/repo", "attribution": "issue"},
                {"branch": "other-repo", "issue_number": 299, "run_id": 123, "repository": "other/repo", "attribution": "issue"},
            ],
            "pr_records": [{"branch": "other-run", "issue_number": 299, "run_id": 999, "repository": "owner/repo", "attribution": "run"}],
        },
        "agent-run/299-123",
    )
    assert result["branch"] == "agent-run/299-123"
    assert result["status"] == "genuine-failure"


def test_reconcile_uses_fallback_only_without_durable_work():
    result = reconcile_runner.reconcile(1, {}, "agent-run/299-123")
    assert result == {
        "status": "genuine-failure",
        "branch": "agent-run/299-123",
        "retry": True,
        "preserve": False,
    }


def test_cli_emits_json():
    script = Path(reconcile_runner.__file__)
    completed = subprocess.run(
        [sys.executable, str(script), "--status", "143", "--fallback-branch", "agent-run/1-2"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(completed.stdout)["status"] == "external-shutdown"


def test_workflow_reconciles_before_fallback_push_and_reports_classification():
    workflow = WORKFLOW.read_text()
    reconciliation = workflow.index("- name: Reconcile durable work")
    push = workflow.index("- name: Ensure work is pushed")
    report = workflow.index("- name: Post run-result comment")
    assert reconciliation < push < report
    assert "reconcile_runner.py" in workflow
    assert "COORDINATOR_STATUS" in workflow
    assert "RECONCILED_STATUS" in workflow
