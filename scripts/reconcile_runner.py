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
    return (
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


def classify(exit_status: int, durable: bool, dispatch_failed: bool = False) -> str:
    if dispatch_failed:
        return "dispatch-failure"
    if exit_status == 0:
        return "completed"
    if exit_status == 1 and durable:
        return "completed-with-warning"
    if exit_status == 124:
        return "timeout"
    if exit_status == 143:
        return "external-shutdown"
    return "genuine-failure"


def reconcile(
    exit_status: int,
    evidence: Mapping[str, object],
    fallback_branch: str,
    dispatch_failed: bool = False,
) -> dict[str, object]:
    scoped = dict(evidence)
    scoped["fallback_branch"] = fallback_branch
    durable = has_durable_evidence(scoped)
    status = classify(exit_status, durable, dispatch_failed)
    candidates = _branches(scoped)[1:]
    branch = next(iter(candidates), None) or fallback_branch
    return {
        "status": status,
        "exit_status": exit_status,
        "branch": branch,
        "retry": status in {"genuine-failure", "dispatch-failure"} and not durable,
        "preserve": durable,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", type=int, required=True)
    parser.add_argument("--evidence", default="{}")
    parser.add_argument("--fallback-branch", required=True)
    parser.add_argument("--dispatch-failed", action="store_true")
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence or "{}")
    except (TypeError, json.JSONDecodeError):
        evidence = {}
    if not isinstance(evidence, Mapping):
        evidence = {}
    print(json.dumps(reconcile(args.status, evidence, args.fallback_branch, args.dispatch_failed), sort_keys=True))


if __name__ == "__main__":
    main()
