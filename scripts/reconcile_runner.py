"""Reconcile a runner exit with work that survived the runner step."""

import argparse
import json
import re
from collections.abc import Mapping


def _records(evidence: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    records = evidence.get(key, [])
    if not isinstance(records, list):
        return []
    return [record for record in records if isinstance(record, Mapping)]


def _attributable(record: Mapping[str, object], evidence: Mapping[str, object]) -> bool:
    repository = record.get("repository")
    expected_repository = evidence.get("repository")
    issue_number = record.get("issue_number")
    expected_issue_number = evidence.get("issue_number")
    if not all(str(value or "") for value in (repository, expected_repository, issue_number, expected_issue_number)):
        return False
    if repository != expected_repository or str(issue_number) != str(expected_issue_number):
        return False
    run_id = record.get("run_id")
    expected_run_id = evidence.get("run_id")
    fallback_branch = record.get("branch")
    expected_fallback_branch = evidence.get("fallback_branch")
    recovery_commit = record.get("branch_commit")
    return (
        record.get("attribution") == "recovery"
        and str(record.get("original_run_url") or "") == str(evidence.get("original_run_url") or "")
        and bool(recovery_commit)
        and (not record.get("pr_url") or recovery_commit == record.get("pr_commit"))
    ) or (
        (
            record.get("attribution") == "run"
            and all(str(value or "") for value in (run_id, expected_run_id))
            and str(run_id) == str(expected_run_id)
        )
        or (
            all(str(value or "") for value in (fallback_branch, expected_fallback_branch))
            and fallback_branch == expected_fallback_branch
        )
    )


def _branches(evidence: Mapping[str, object]) -> list[str]:
    branches = [evidence.get("fallback_branch")]
    branches.extend(record.get("branch") for record in _records(evidence, "work_records") if _attributable(record, evidence))
    branches.extend(record.get("branch") for record in _records(evidence, "pr_records") if _attributable(record, evidence))
    branches.extend(record.get("branch") for record in _records(evidence, "recovery_records") if _attributable(record, evidence))
    return [branch for branch in branches if isinstance(branch, str) and branch]


def has_durable_evidence(evidence: Mapping[str, object]) -> bool:
    updated = str(evidence.get("progress_updated_at") or "")
    started = str(evidence.get("coordinator_started_at") or "")
    run_id = str(evidence.get("run_id") or "")
    body = str(evidence.get("progress_body") or "")
    progress = bool(
        updated > started
        and updated
        and started
        and run_id
        and re.search(rf"/actions/runs/{re.escape(run_id)}(?:\b|/)", body)
        and re.search(r"agent-run/|/pull(?:/|\b)|completed-with-warning|completed", body)
    )
    return bool(progress or _branches(evidence)[1:])


def classify(
    exit_status: int | None,
    durable: bool = False,
    *,
    conclusion: str = "",
    cancelled: bool = False,
    runner_lost: bool = False,
    fatal_reason: str = "",
    resource_failure: bool = False,
    application_failure: bool = False,
    infrastructure_failure: bool = False,
) -> str:
    """Classify termination evidence without allowing surviving work to imply success."""
    del durable
    if exit_status == 124 or conclusion == "timed_out":
        return "timeout"
    if cancelled or conclusion == "cancelled":
        return "cancellation"
    if exit_status == 143:
        return "signal-143"
    if runner_lost:
        return "runner-loss"
    if fatal_reason:
        return "provider"
    if resource_failure:
        return "resource"
    if exit_status == 0 and (infrastructure_failure or conclusion == "failure"):
        return "unknown"
    if exit_status == 0 and not application_failure:
        return "success"
    if exit_status is not None or application_failure:
        return "application"
    return "unknown"


def reconcile(
    exit_status: int | None,
    evidence: Mapping[str, object],
    fallback_branch: str,
    classification: str | None = None,
) -> dict[str, object]:
    scoped = dict(evidence)
    scoped["fallback_branch"] = fallback_branch
    durable = has_durable_evidence(scoped)
    inferred = classify(
        exit_status,
        durable,
        conclusion=str(scoped.get("conclusion") or ""),
        cancelled=bool(scoped.get("cancelled")),
        runner_lost=bool(scoped.get("runner_lost")),
        fatal_reason=str(scoped.get("fatal_reason") or ""),
        resource_failure=bool(scoped.get("resource_failure")),
        application_failure=bool(scoped.get("application_failure")),
        infrastructure_failure=bool(scoped.get("infrastructure_failure")),
    )
    status = inferred if classification == "success" and inferred != "success" else classification or inferred
    candidates = _branches(scoped)[1:]
    branch = next(iter(candidates), None) or fallback_branch
    return {
        "status": status,
        "branch": branch,
        "retry": status in {"application", "provider", "resource", "unknown"} and not durable,
        "preserve": durable,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", type=int)
    parser.add_argument("--evidence", default="{}")
    parser.add_argument("--fallback-branch", required=True)
    parser.add_argument("--classification")
    parser.add_argument("--classify-only", action="store_true")
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence or "{}")
    except (TypeError, json.JSONDecodeError):
        evidence = {}
    if not isinstance(evidence, Mapping):
        evidence = {}
    if args.classify_only:
        print(classify(args.status, **{
            key: value for key, value in evidence.items()
            if key in {"conclusion", "cancelled", "runner_lost", "fatal_reason", "resource_failure", "application_failure", "infrastructure_failure"}
        }))
        return
    print(json.dumps(reconcile(args.status, evidence, args.fallback_branch, args.classification), sort_keys=True))


if __name__ == "__main__":
    main()
