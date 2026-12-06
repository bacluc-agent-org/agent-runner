"""Reconcile a runner exit with work that survived the runner step."""

import argparse
import json
from collections.abc import Mapping


def has_durable_evidence(evidence: Mapping[str, object]) -> bool:
    return bool(
        evidence.get("progress")
        or evidence.get("pr_urls")
        or evidence.get("remote_branches")
        or evidence.get("pr_head_branches")
    )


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
    durable = has_durable_evidence(evidence)
    status = classify(exit_status, durable)
    head_branches = evidence.get("pr_head_branches") or []
    remote_branches = evidence.get("remote_branches") or []
    candidates = [branch for branch in remote_branches if branch not in {"main", "master", "stability-v2"}]
    candidates.sort(key=lambda branch: (not branch.startswith("agent-run/"), branch))
    branch = next(iter(head_branches), None) or next(iter(candidates), None) or fallback_branch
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
    evidence = json.loads(args.evidence)
    print(json.dumps(reconcile(args.status, evidence, args.fallback_branch), sort_keys=True))


if __name__ == "__main__":
    main()
