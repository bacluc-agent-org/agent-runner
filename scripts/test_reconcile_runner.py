import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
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
    assert result["status"] == "completed-with-warning"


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
    assert result["status"] == "completed-with-warning"


def test_missing_repository_identity_is_not_attributable():
    result = reconcile_runner.reconcile(
        1,
        {"work_records": [{"branch": "attacker", "attribution": "run"}]},
        "agent-run/299-123",
    )
    assert result["status"] == "genuine-failure"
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
    assert result["status"] == "genuine-failure"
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
    assert result["status"] == "genuine-failure"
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
    assert result["status"] == "genuine-failure"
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
            "status": "genuine-failure",
            "branch": "agent-run/1-2",
            "retry": True,
            "preserve": False,
        }


def test_malformed_record_fields_are_no_durable_work():
    for field in (1, {}, "records", None, [1, "record", {}]):
        assert reconcile_runner.reconcile(
            1,
            {"work_records": field, "pr_records": field},
            "agent-run/1-2",
        ) == {
            "status": "genuine-failure",
            "branch": "agent-run/1-2",
            "retry": True,
            "preserve": False,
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


def test_reconciliation_pr_stream_handles_pretty_printed_gh_json():
    workflow = WORKFLOW.read_text()
    start = workflow.index('gh pr list -R "$GITHUB_REPOSITORY" --state open')
    end = workflow.index("\n              done || true", start) + len("\n              done || true")
    fragment = workflow[start:end]

    with TemporaryDirectory() as directory:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        fake_gh = bin_dir / "gh"
        fake_gh.write_text(
            "#!/usr/bin/env bash\n"
            "cat <<'JSON'\n"
            "[\n"
            '  {"url":"https://github.com/owner/repo/pull/7",'
            '"headRefName":"feature/issue-16",'
            '"body":"Tracked in https://github.com/todo/issues/16"},\n'
            '  {"url":"https://github.com/owner/repo/pull/8",'
            '"headRefName":"feature/other",'
            '"body":"unrelated"}\n'
            "]\n"
            "JSON\n"
        )
        fake_gh.chmod(0o755)
        records_file = root / "records"
        setup = (
            f"issue_url=https://github.com/todo/issues/16\n"
            f"run_url=https://github.com/owner/repo/actions/runs/99\n"
            f"records_file={records_file}\n"
            "repo_slug=owner/repo\n"
            "ISSUE_NUMBER=16\n"
            "GITHUB_RUN_ID=99\n"
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", setup + fragment],
            cwd=WORKFLOW.parents[2],
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
        )
        records_text = records_file.read_text()

    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in records_text.splitlines()]
    assert records == [
        {
            "url": "https://github.com/owner/repo/pull/7",
            "branch": "feature/issue-16",
            "attribution": "issue",
            "kind": "pr",
            "repository": "owner/repo",
            "issue_number": "16",
            "run_id": "99",
        }
    ]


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
