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
    return (
        record.get("repository") == evidence.get("repository")
        and str(record.get("issue_number")) == str(evidence.get("issue_number"))
        and (
            (
                record.get("attribution") == "run"
                and str(record.get("run_id")) == str(evidence.get("run_id"))
            )
            or record.get("branch") == evidence.get("fallback_branch")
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


def classify(exit_status: int, durable: bool) -> str:
    if exit_status == 0:
        return "completed"
    if exit_status == 1 and durable:
        return "completed-with-warning"
    if exit_status == 124:
        return "timeout"
    if exit_status == 143:
        return "external-shutdown"
    return "genuine-failure"


def reconcile(exit_status: int, evidence: Mapping[str, object], fallback_branch: str) -> dict[str, object]:
    scoped = dict(evidence)
    scoped["fallback_branch"] = fallback_branch
    durable = has_durable_evidence(scoped)
    status = classify(exit_status, durable)
    candidates = _branches(scoped)[1:]
    branch = next(iter(candidates), None) or fallback_branch
    return {
        "status": status,
        "branch": branch,
        "retry": status == "genuine-failure" and not durable,
        "preserve": durable,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", type=int, required=True)
    parser.add_argument("--evidence", default="{}")
    parser.add_argument("--fallback-branch", required=True)
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence or "{}")
    except (TypeError, json.JSONDecodeError):
        evidence = {}
    if not isinstance(evidence, Mapping):
        evidence = {}
    print(json.dumps(reconcile(args.status, evidence, args.fallback_branch), sort_keys=True))


if __name__ == "__main__":
    main()
