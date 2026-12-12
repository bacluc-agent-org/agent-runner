import json
import subprocess
import sys
from pathlib import Path

import reconcile_runner

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/opencode.yml"


def test_status_classification_prefers_exit_code_over_durable_evidence():
    assert reconcile_runner.classify(0, durable=True) == "success"
    assert reconcile_runner.classify(1, durable=True) == "application"
    assert reconcile_runner.classify(1, durable=False) == "application"
    assert reconcile_runner.classify(124, durable=True) == "timeout"
    assert reconcile_runner.classify(143, durable=True) == "signal-143"
    assert reconcile_runner.classify(2, durable=True) == "application"


def test_interruption_classification_precedence_and_no_false_success():
    classify = reconcile_runner.classify
    cases = (
        (124, {"cancelled": True}, "timeout"),
        (124, {"conclusion": "timed_out"}, "timeout"),
        (143, {"cancelled": True}, "cancellation"),
        (0, {"cancelled": True}, "cancellation"),
        (143, {}, "signal-143"),
        (2, {"runner_lost": True}, "runner-loss"),
        (2, {"fatal_reason": "provider auth"}, "provider"),
        (2, {"resource_failure": True}, "resource"),
        (0, {"resource_failure": True}, "resource"),
        (None, {"application_failure": True}, "application"),
        (0, {"infrastructure_failure": True}, "unknown"),
        (2, {"infrastructure_failure": True}, "unknown"),
        (None, {"infrastructure_failure": True}, "unknown"),
        (0, {"infrastructure_failure": True, "application_failure": True}, "unknown"),
        (2, {"infrastructure_failure": True, "fatal_reason": "provider auth"}, "provider"),
        (124, {"infrastructure_failure": True}, "timeout"),
        (143, {"infrastructure_failure": True}, "signal-143"),
        (0, {"conclusion": "failure"}, "unknown"),
        (2, {}, "application"),
        (None, {}, "unknown"),
        (0, {"fatal_reason": "provider auth"}, "provider"),
    )
    for status, context, expected in cases:
        assert classify(status, **context) == expected


def test_run_conclusion_and_ambiguous_runner_loss_are_classified_safely():
    assert reconcile_runner.classify(None, conclusion="timed_out") == "timeout"
    assert reconcile_runner.classify(None, conclusion="cancelled") == "cancellation"
    assert reconcile_runner.classify(2, runner_lost=False) == "application"
    assert reconcile_runner.classify(None) == "unknown"


def test_durable_evidence_and_untrusted_success_override_never_hide_failure():
    result = reconcile_runner.reconcile(143, {"branch_records": [{"branch": "work"}]}, "agent-run/1-2", "success")
    assert result["status"] == "signal-143"


def test_recovery_reuses_only_identity_and_commit_matched_branch_and_pr():
    evidence = {
        "repository": "owner/repo",
        "issue_number": 12,
        "original_run_url": "https://github.com/owner/repo/actions/runs/44",
        "recovery_records": [{
            "branch": "topic",
            "repository": "owner/repo",
            "issue_number": 12,
            "attribution": "recovery",
            "original_run_url": "https://github.com/owner/repo/actions/runs/44",
            "branch_commit": "abc123",
            "expected_commit": "abc123",
            "pr_url": "https://github.com/owner/repo/pull/9",
            "pr_commit": "abc123",
        }],
    }
    assert reconcile_runner.reconcile(1, evidence, "agent-run/12-55")["branch"] == "topic"
    evidence["recovery_records"][0]["pr_commit"] = "different"
    assert reconcile_runner.reconcile(1, evidence, "agent-run/12-55")["branch"] == "agent-run/12-55"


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
        "run_id": 123,
        "progress_body": "Run: https://github.com/owner/repo/actions/runs/123\nOpen PR: https://github.com/owner/repo/pull/1",
    })
    assert not reconcile_runner.has_durable_evidence({})


def test_reconcile_reuses_existing_branch_and_does_not_retry():
    result = reconcile_runner.reconcile(
        1,
        {
            "issue_number": 299,
            "run_id": 123,
            "repository": "owner/repo",
            "pr_records": [{"branch": "feature", "issue_number": 299, "run_id": 123, "repository": "owner/repo", "attribution": "run"}],
        },
        "agent-run/299-123",
    )
    assert result == {
        "status": "application",
        "branch": "feature",
    }


def test_reconcile_accepts_validated_pushed_repository_slugs_only():
    evidence = {
        "issue_number": 299,
        "run_id": 123,
        "repository": "Owner/Repo",
        "pushed_repositories": ["BacLuc-Agent/Work"],
        "branch_commit": "abc1234",
        "pr_records": [{
            "branch": "feature",
            "branch_commit": "abc1234",
            "issue_number": 299,
            "run_id": 123,
            "repository": "bacluc-agent/work",
            "attribution": "run",
        }],
    }
    assert reconcile_runner.reconcile(1, evidence, "agent-run/299-123")["branch"] == "feature"
    evidence["pr_records"][0]["repository"] = "untrusted.example/work"
    assert reconcile_runner.reconcile(1, evidence, "agent-run/299-123")["branch"] == "agent-run/299-123"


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
    assert result["status"] == "application"


def test_correlated_branch_only_record_is_reused_but_historical_issue_match_is_ignored():
    result = reconcile_runner.reconcile(
        1,
        {
            "issue_number": 299,
            "run_id": 123,
            "repository": "owner/repo",
            "work_records": [
                {"branch": "pushed-by-this-run", "issue_number": 299, "run_id": 123, "repository": "owner/repo", "attribution": "run"},
                {"branch": "historical-branch", "issue_number": 299, "repository": "owner/repo", "attribution": "issue"},
            ],
        },
        "agent-run/299-123",
    )
    assert result["branch"] == "pushed-by-this-run"
    assert result["status"] == "application"


def test_exact_fallback_branch_correlation_is_reusable_without_run_attribution():
    result = reconcile_runner.reconcile(
        1,
        {
            "issue_number": 299,
            "run_id": 123,
            "repository": "owner/repo",
            "work_records": [
                {"branch": "agent-run/299-123", "issue_number": 299, "repository": "owner/repo", "attribution": "issue"},
            ],
        },
        "agent-run/299-123",
    )
    assert result["branch"] == "agent-run/299-123"
    assert result["status"] == "application"


def test_missing_repository_identity_is_not_attributable():
    result = reconcile_runner.reconcile(
        1,
        {"work_records": [{"branch": "attacker", "attribution": "run"}]},
        "agent-run/299-123",
    )
    assert result["status"] == "application"
    assert result["branch"] == "agent-run/299-123"


def test_missing_issue_identity_is_not_attributable():
    result = reconcile_runner.reconcile(
        1,
        {
            "repository": "owner/repo",
            "run_id": 123,
            "work_records": [{"branch": "attacker", "attribution": "run", "repository": "owner/repo"}],
        },
        "agent-run/299-123",
    )
    assert result["status"] == "application"
    assert result["branch"] == "agent-run/299-123"


def test_missing_run_identity_is_not_attributable():
    result = reconcile_runner.reconcile(
        1,
        {
            "repository": "owner/repo",
            "issue_number": 299,
            "work_records": [{"branch": "attacker", "attribution": "run", "repository": "owner/repo", "issue_number": 299}],
        },
        "agent-run/299-123",
    )
    assert result["status"] == "application"
    assert result["branch"] == "agent-run/299-123"


def test_missing_fallback_identity_is_not_attributable():
    result = reconcile_runner.reconcile(
        1,
        {
            "repository": "owner/repo",
            "issue_number": 299,
            "run_id": 123,
            "work_records": [{"attribution": "issue", "repository": "owner/repo", "issue_number": 299}],
        },
        "agent-run/299-123",
    )
    assert result["status"] == "application"
    assert result["branch"] == "agent-run/299-123"


def test_historical_progress_urls_are_not_durable():
    assert not reconcile_runner.has_durable_evidence({
        "coordinator_started_at": "2026-01-01T00:00:00Z",
        "progress_updated_at": "2026-01-01T00:01:00Z",
        "run_id": 123,
        "progress_body": "Run: https://github.com/owner/repo/actions/runs/999\nbranch `agent-run/299-999`",
    })


def test_reconcile_uses_fallback_only_without_durable_work():
    result = reconcile_runner.reconcile(1, {}, "agent-run/299-123")
    assert result == {
        "status": "application",
        "branch": "agent-run/299-123",
    }


def test_cli_emits_json():
    script = Path(reconcile_runner.__file__)
    completed = subprocess.run(
        [sys.executable, str(script), "--status", "143", "--fallback-branch", "agent-run/1-2"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(completed.stdout)["status"] == "signal-143"


def test_cli_treats_empty_or_malformed_evidence_as_no_durable_work():
    script = Path(reconcile_runner.__file__)
    for evidence in ("", "not-json"):
        completed = subprocess.run(
            [sys.executable, str(script), "--status", "1", "--evidence", evidence, "--fallback-branch", "agent-run/1-2"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert json.loads(completed.stdout) == {
            "status": "application",
            "branch": "agent-run/1-2",
        }


def test_malformed_record_fields_are_no_durable_work():
    for field in (1, {}, "records", None, [1, "record", {}]):
        assert reconcile_runner.reconcile(
            1,
            {"work_records": field, "pr_records": field},
            "agent-run/1-2",
        ) == {
            "status": "application",
            "branch": "agent-run/1-2",
        }


def test_workflow_reconciles_before_fallback_push_and_reports_classification():
    workflow = WORKFLOW.read_text()
    reconciliation = workflow.index("- name: Reconcile durable work")
    push = workflow.index("- name: Ensure work is pushed")
    report = workflow.index("- name: Post run-result comment")
    assert reconciliation < push < report
    assert "reconcile_runner.py" in workflow
    assert "COORDINATOR_STATUS" in workflow
    assert "RECONCILED_STATUS" in workflow


def test_workflow_preserves_always_cancellation_and_job_status_context():
    workflow = WORKFLOW.read_text()
    assert "if: always()" in workflow
    assert "COORDINATOR_OUTCOME: ${{ steps.coordinator.outcome }}" in workflow
    assert "job.status == 'cancelled'" in workflow
    assert "RUN_CONCLUSION: ${{ job.status }}" in workflow


def test_fallback_push_is_limited_to_validated_target_repository():
    push = workflow = WORKFLOW.read_text()
    push = workflow[workflow.index("- name: Ensure work is pushed") : workflow.index("- name: Emit loop-termination metrics")]
    assert 'repo_dir="$GITHUB_WORKSPACE"' in push
    assert 'repo_slug" == "$GITHUB_REPOSITORY"' in push
    assert 'git -C "$repo_dir" remote get-url origin' in push
    assert 'find "$GITHUB_WORKSPACE"' not in push
    assert 'git push -u origin' in push


def test_reconciliation_uses_target_repository_and_only_target_checkout():
    workflow = WORKFLOW.read_text()
    reconciliation = workflow[:workflow.index("- name: Ensure work is pushed")]
    assert 'issue_url="https://github.com/$ISSUE_REPOSITORY/issues/$ISSUE_NUMBER"' in reconciliation
    assert 'python3 - "$GITHUB_REPOSITORY" "$ISSUE_NUMBER"' in reconciliation
    assert 'repo_dir="$GITHUB_WORKSPACE"' in reconciliation
    assert 'repo_slug" == "$GITHUB_REPOSITORY"' in reconciliation
    assert 'find "$GITHUB_WORKSPACE"' not in reconciliation


def test_reconciliation_embedded_python_is_not_indented_in_heredoc():
    workflow = WORKFLOW.read_text()
    python_start = workflow.index("<<'PY'", workflow.index("evidence=$(python3")) + len("<<'PY'\n")
    python_end = workflow.index("\n          PY", python_start)
    embedded = workflow[python_start:python_end].splitlines()
    assert embedded[0] == "          import json"
    assert embedded[1] == "          import sys"
