#!/usr/bin/env python3
"""Derive task clusters and model recommendations from the permanent progress comments."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

MARKER = "<!-- agent-progress -->"
CACHE_TITLE = "model-task-clusters cache"
CACHE_LABEL = "agent-ignore"
CACHE_VERSION = 1
CACHE_MAX_AGE_DAYS = 30
CACHE_BODY_LIMIT = 60000
MIN_N = 5
MIN_DISTINCT_ISSUES = 3
MIN_WILSON_LB = 0.5
ACTION_RUNS_HEADING = "### Action runs"
KINDS = (
    "security",
    "ci-workflow",
    "docs",
    "test",
    "dependency",
    "infra",
    "config",
    "refactor",
    "bugfix",
    "feature",
    "other",
)
FREE_MODEL_RE = re.compile(r"(?:-|:)free$|big-pickle")
RUN_URL_RE = re.compile(
    r"https?://github\.com/"
    r"(?P<repo>bacluc-agent-org/agent-runner(?:-2)?|bacluc-agent/agent-runner)"
    r"/actions/runs/(?P<id>\d+)"
)
KIND_PATTERNS = {
    "security": r"\b(?:security|vulnerabilit\w*|cve|secret\w*|credential\w*|authenticat\w*"
    r"|authori[sz]\w*|injection|xss|csrf|sanitiz\w*|permission\w*)\b",
    "ci-workflow": r"\b(?:ci|workflow\w*|github actions|actionlint|pipeline\w*)\b",
    "docs": r"\b(?:docs?|documentation|readme|typos?|markdown|changelog)\b",
    "test": r"\b(?:tests?|pytest|unittest|e2e|playwright|coverage|flaky|spec)\b",
    "dependency": r"\b(?:dependenc\w*|depend\w*|bump\w*|upgrade\w*|version\w*|renovate)\b",
    "infra": r"\b(?:infra\w*|deploy\w*|provision\w*|kubernetes|docker|container\w*|server\w*"
    r"|terraform\w*|ansible|pyinfra)\b",
    "config": r"\b(?:config\w*|settings?|env|variables?|options?)\b",
    "refactor": r"\b(?:refactor\w*|rename\w*|restructur\w*|cleanup|clean up|simplif\w*"
    r"|split|move)\b",
    "bugfix": r"\b(?:fix|bug|bugs|error\w*|broken|crash\w*|fail\w*|regression\w*|wrong"
    r"|incorrect)\b",
    "feature": r"\b(?:add|implement\w*|create|feature\w*|support\w*|introduc\w*|new)\b",
}
COMPILED_KINDS = [
    (kind, re.compile(KIND_PATTERNS[kind], re.IGNORECASE)) for kind in KINDS if kind in KIND_PATTERNS
]
EXCLUDED_SUMMARY_RE = re.compile(
    r"expected|control|not claimed as testing|reproduction", re.IGNORECASE
)
PENDING_RE = re.compile(r"^\s*$|\b(?:pending|running|in progress|started)\b", re.IGNORECASE)
FAILURE_RE = re.compile(
    r"❌|\b(?:fail|failed|failure|fatal|error|cancel(?:led|ed)?|blocked|timeout)\b", re.IGNORECASE
)
SUCCESS_RE = re.compile(
    r"✅|\b(?:success|successful|succeeded|completed|done|passed)\b", re.IGNORECASE
)
REJECTED_MODELS = {
    "",
    "-",
    "—",
    "–",
    "n/a",
    "na",
    "none",
    "unknown",
    "ci.yml",
    "workflow default",
    "automatic push",
}


def run_gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def classify_issue(title: str, body: str) -> str:
    """Task kind by fixed priority over the title, then the remaining issue body."""
    text = re.sub(r"<details>.*?</details>", " ", body or "", flags=re.IGNORECASE | re.DOTALL)
    text = re.split(r"(?im)^##\s+how to implement\b", text, maxsplit=1)[0]
    for kind, pattern in COMPILED_KINDS:
        if pattern.search(title or "") or pattern.search(text):
            return kind
    return "other"


def classify_result(result: str, summary: str = "") -> str:
    """success, failure, pending or unknown; expected-failure rows are not evidence."""
    text = (result or "").strip()
    if not text or PENDING_RE.search(text):
        return "pending"
    if FAILURE_RE.search(text):
        return "unknown" if EXCLUDED_SUMMARY_RE.search(summary or "") else "failure"
    if SUCCESS_RE.search(text):
        return "success"
    return "unknown"


def normalize_model(raw: str) -> str | None:
    model = (raw or "").strip().strip("`").strip()
    model = re.sub(r"\s*\(dispatch\)\s*$", "", model, flags=re.IGNORECASE).strip()
    if model.casefold() in REJECTED_MODELS or " " in model:
        return None
    if model == "big-pickle":
        return "opencode/big-pickle"
    return model if "/" in model else None


def normalize_run_url(url: str) -> str | None:
    match = RUN_URL_RE.search((url or "").replace("\\", ""))
    if match is None:
        return None
    return f"https://github.com/{match.group('repo')}/actions/runs/{match.group('id')}"


def _split_cells(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.replace("\\|", "|").strip() for cell in re.split(r"(?<!\\)\|", inner)]


def parse_progress_rows(
    body: str, issue_number: int, kind: str, agent: str = "coordinator"
) -> list[dict]:
    """The deduplicated `### Action runs` rows of one progress comment, last row wins."""
    lines = (body or "").splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == ACTION_RUNS_HEADING)
    except StopIteration:
        return []
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")), len(lines)
    )
    rows: dict[str, dict] = {}
    for line in lines[start + 1 : end]:
        if not line.startswith("|"):
            continue
        cells = _split_cells(line)
        if len(cells) < 4 or set(cells[0]) <= set("- ") or cells[0].casefold() == "run":
            continue
        run_url = normalize_run_url(cells[0])
        model = normalize_model(cells[1])
        if run_url is None or model is None:
            continue
        summary = cells[2]
        failure_reason = cells[4] if len(cells) > 4 else ""
        rows[run_url] = {
            "issue": int(issue_number),
            "kind": kind,
            "agent": agent,
            "model": model,
            "run_url": run_url,
            "outcome": classify_result(cells[3], summary),
            "summary": summary,
            "failure_reason": failure_reason,
        }
    return list(rows.values())


def authenticated_login() -> str:
    return run_gh("api", "user", "--jq", ".login").strip()


def _load_comments(repo: str, number: int) -> list[dict]:
    comments = json.loads(
        run_gh("api", "--paginate", f"repos/{repo}/issues/{number}/comments?per_page=100")
    )
    if comments and isinstance(comments[0], list):
        comments = [comment for page in comments for comment in page]
    return comments


def newest_marker_comment(comments: list[dict], login: str) -> dict | None:
    mine = [
        comment
        for comment in comments
        if (comment.get("user") or {}).get("login") == login
        and MARKER in (comment.get("body") or "")
    ]
    return max(mine, key=lambda comment: comment.get("created_at") or "", default=None)


def collect(repo: str, limit: int = 100, since_days: int = 90) -> list[dict]:
    """Action-run rows from the permanent progress comments of recently updated issues."""
    login = authenticated_login()
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%d")
    query = f"repo:{repo} is:issue agent-progress in:comments updated:>={since}"
    page = min(max(int(limit), 1), 100)
    payload = json.loads(
        run_gh(
            "api",
            f"search/issues?q={quote(query)}&sort=updated&order=desc&per_page={page}",
        )
    )
    observations: list[dict] = []
    for item in payload.get("items", [])[:limit]:
        if "pull_request" in item:
            continue
        labels = {label.get("name", "") for label in item.get("labels", [])}
        if CACHE_LABEL in labels:
            continue
        number = item.get("number")
        try:
            comment = newest_marker_comment(_load_comments(repo, number), login)
            if comment is None:
                continue
            kind = classify_issue(item.get("title") or "", item.get("body") or "")
            observations.extend(
                parse_progress_rows(comment.get("body") or "", number, kind)
            )
        except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
            print(f"warning: skipping issue #{number}: {error}", file=sys.stderr)
    return observations


def wilson_lower_bound(successes: int, n: int, z: float = 1.96) -> float:
    """Wilson score interval lower bound for a binomial success rate."""
    if n == 0:
        return 0.0
    p = successes / n
    denominator = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return round(max(0.0, (centre - margin) / denominator), 3)


def cost_tier(model: str) -> str:
    return "free" if FREE_MODEL_RE.search(model) else "paid"


def _model_ranking(model: dict) -> tuple:
    return (
        model["cost_tier"] != "free",
        -model["wilson_lb"],
        -model["success_rate"],
        -model["n"],
        model["model"],
    )


def aggregate(observations: list[dict]) -> dict[str, dict]:
    """Per cluster key (agent:kind, agent:*, *:*) totals and per-model results."""
    final = [row for row in observations if row.get("outcome") in ("success", "failure")]
    grouped: dict[str, dict] = {}
    for row in final:
        agent = row.get("agent") or "coordinator"
        kind = row.get("kind") or "other"
        for key, cluster_agent, cluster_kind in (
            (f"{agent}:{kind}", agent, kind),
            (f"{agent}:*", agent, "*"),
            ("*:*", "*", "*"),
        ):
            grouped.setdefault(
                key, {"agent": cluster_agent, "kind": cluster_kind, "rows": []}
            )["rows"].append(row)
    clusters = {}
    for key, cluster in grouped.items():
        rows = cluster["rows"]
        by_model: dict[str, dict] = {}
        for row in rows:
            entry = by_model.setdefault(
                row["model"], {"n": 0, "successes": 0, "issues": set()}
            )
            entry["n"] += 1
            entry["successes"] += 1 if row["outcome"] == "success" else 0
            entry["issues"].add(row["issue"])
        models = [
            {
                "model": model,
                "n": entry["n"],
                "distinct_issues": len(entry["issues"]),
                "success_rate": round(entry["successes"] / entry["n"], 3),
                "wilson_lb": wilson_lower_bound(entry["successes"], entry["n"]),
                "cost_tier": cost_tier(model),
            }
            for model, entry in by_model.items()
        ]
        models.sort(key=_model_ranking)
        successes = sum(1 for row in rows if row["outcome"] == "success")
        clusters[key] = {
            "agent": cluster["agent"],
            "kind": cluster["kind"],
            "n": len(rows),
            "distinct_issues": len({row["issue"] for row in rows}),
            "success_rate": round(successes / len(rows), 3),
            "wilson_lb": wilson_lower_bound(successes, len(rows)),
            "models": models[:10],
        }
    return clusters


def recommend(cluster: dict | None) -> str | None:
    """Best eligible model of a cluster: free before paid, higher reliability first."""
    eligible = []
    for model in (cluster or {}).get("models") or []:
        if not isinstance(model, dict):
            continue
        name = model.get("model")
        n = model.get("n")
        distinct_issues = model.get("distinct_issues")
        wilson_lb = model.get("wilson_lb")
        if (
            not isinstance(name, str)
            or not name.strip()
            or isinstance(n, bool)
            or not isinstance(n, (int, float))
            or not math.isfinite(n)
            or isinstance(distinct_issues, bool)
            or not isinstance(distinct_issues, (int, float))
            or not math.isfinite(distinct_issues)
            or isinstance(wilson_lb, bool)
            or not isinstance(wilson_lb, (int, float))
            or not math.isfinite(wilson_lb)
            or not 0 <= wilson_lb <= 1
            or n < MIN_N
            or distinct_issues < MIN_DISTINCT_ISSUES
            or wilson_lb < MIN_WILSON_LB
        ):
            continue
        success_rate = model.get("success_rate", 0)
        if (
            isinstance(success_rate, bool)
            or not isinstance(success_rate, (int, float))
            or not math.isfinite(success_rate)
        ):
            success_rate = 0
        eligible.append((name, n, distinct_issues, wilson_lb, success_rate))
    eligible.sort(
        key=lambda item: (
            cost_tier(item[0]) != "free",
            -item[3],
            -item[4],
            -item[1],
            item[0],
        )
    )
    return eligible[0][0] if eligible else None


def _cache_is_fresh(cache: dict, now: datetime | None = None) -> bool:
    if not isinstance(cache, dict) or cache.get("version") != CACHE_VERSION:
        return False
    if not isinstance(cache.get("clusters"), dict):
        return False
    try:
        generated = datetime.fromisoformat(str(cache.get("generated_at", "")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return now - generated <= timedelta(days=CACHE_MAX_AGE_DAYS)


def recommendation_for(cache: dict, agent: str = "coordinator", kind: str = "other") -> dict | None:
    """First usable recommendation for agent:kind, then agent:*, then *:*."""
    if not _cache_is_fresh(cache):
        return None
    clusters = cache["clusters"]
    for key in (f"{agent}:{kind}", f"{agent}:*", "*:*"):
        cluster = clusters.get(key)
        if not isinstance(cluster, dict):
            continue
        model = recommend(cluster)
        if model is None:
            continue
        return {
            "model": model,
            "kind": kind,
            "cluster": key,
            "note": (
                f"{cluster.get('n', 0)} final runs over {cluster.get('distinct_issues', 0)} issues, "
                f"success rate {cluster.get('success_rate', 0)}, "
                f"Wilson lower bound {cluster.get('wilson_lb', 0)}"
            ),
        }
    return None


def resolve_cache_issue(repo: str, create: bool = False) -> str | None:
    override = os.environ.get("MODEL_TASK_CLUSTERS_CACHE_ISSUE", "").strip()
    if override:
        return override
    try:
        query = f'repo:{repo} is:issue in:title "{CACHE_TITLE}"'
        payload = json.loads(run_gh("api", f"search/issues?q={quote(query)}&per_page=10"))
        for item in payload.get("items", []):
            if (item.get("title") or "").strip() == CACHE_TITLE:
                return str(item["number"])
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        print(f"warning: cache issue search failed: {error}", file=sys.stderr)
    if not create:
        return None
    try:
        url = run_gh(
            "issue", "create", "-R", repo, "--title", CACHE_TITLE, "--body", "{}",
            "--label", CACHE_LABEL,
        ).strip()
    except subprocess.CalledProcessError as error:
        print(
            f"warning: creating the cache issue with label {CACHE_LABEL} failed; retrying "
            f"without it: {error}",
            file=sys.stderr,
        )
        try:
            url = run_gh(
                "issue", "create", "-R", repo, "--title", CACHE_TITLE, "--body", "{}"
            ).strip()
        except (subprocess.CalledProcessError, OSError) as retry_error:
            print(f"warning: could not create the cache issue: {retry_error}", file=sys.stderr)
            return None
    match = re.search(r"/issues/(\d+)", url)
    return match.group(1) if match else None


def load_cache(repo: str, issue: str) -> dict:
    try:
        body = run_gh("issue", "view", str(issue), "-R", repo, "--json", "body", "--jq", ".body")
        cache = json.loads(body)
        return cache if isinstance(cache, dict) else {}
    except (subprocess.CalledProcessError, OSError, ValueError):
        return {}


def write_cache(repo: str, issue: str, cache: dict) -> bool:
    body = json.dumps(cache, separators=(",", ":"))
    size = len(body.encode("utf-8"))
    if size > CACHE_BODY_LIMIT:
        print(
            f"warning: cache body is {size} bytes, over the {CACHE_BODY_LIMIT} byte limit; "
            f"not writing",
            file=sys.stderr,
        )
        return False
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", encoding="utf-8", delete=False
    ) as handle:
        handle.write(body)
        path = handle.name
    try:
        run_gh("issue", "edit", str(issue), "-R", repo, "--body-file", path)
    except (subprocess.CalledProcessError, OSError) as error:
        print(f"warning: failed to write the cache issue {issue}: {error}", file=sys.stderr)
        return False
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return True


def build_cache(clusters: dict[str, dict], window_days: int) -> dict:
    entries = {}
    for key, cluster in clusters.items():
        models = [model for model in cluster.get("models", []) if isinstance(model, dict)][:10]
        recommended = recommend({"models": models})
        if recommended is None:
            continue
        winner = next((model for model in models if model["model"] == recommended), {})
        entries[key] = {
            "agent": cluster["agent"],
            "kind": cluster["kind"],
            "recommended": recommended,
            "cost_tier": winner.get("cost_tier", "paid"),
            "n": winner.get("n", 0),
            "distinct_issues": winner.get("distinct_issues", 0),
            "success_rate": winner.get("success_rate", 0),
            "wilson_lb": winner.get("wilson_lb", 0),
            "models": models,
        }
    return {
        "version": CACHE_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": window_days,
        "clusters": entries,
    }


def load_available_models(path: str) -> list[str]:
    if not path:
        return []
    try:
        return [
            line.strip()
            for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except OSError as error:
        print(f"warning: cannot read available models from {path}: {error}", file=sys.stderr)
        return []


def render_report(
    observations: list[dict],
    clusters: dict[str, dict],
    available_models: list[str] | None = None,
    cache_issue: str | None = None,
    window_days: int = 90,
) -> str:
    final = [row for row in observations if row.get("outcome") in ("success", "failure")]
    distinct_issues = len({row["issue"] for row in observations})
    tried = {row["model"] for row in observations}
    untried = [model for model in available_models or [] if model not in tried]
    lines = [
        "## Model and task analysis",
        "",
        f"- Window: last {window_days} days",
        f"- Issues: {distinct_issues}; run rows: {len(observations)}; "
        f"final outcomes: {len(final)}; pending/inconclusive: {len(observations) - len(final)}",
        f"- Cache issue: #{cache_issue}" if cache_issue else "- Cache issue: none",
        f"- Thresholds: n >= {MIN_N}, distinct issues >= {MIN_DISTINCT_ISSUES}, "
        f"Wilson lower bound >= {MIN_WILSON_LB}",
        "",
        "### Recommendations",
        "",
        "| Cluster | Model | Cost | n | Issues | Success | Wilson LB |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    recommended = [
        (key, cluster) for key, cluster in clusters.items() if recommend(cluster)
    ]
    recommended.sort(key=lambda item: (-item[1]["n"], item[0]))
    for key, cluster in recommended[:15]:
        model = recommend(cluster)
        entry = next((row for row in cluster["models"] if row["model"] == model), {})
        lines.append(
            f"| {key} | {model} | {entry.get('cost_tier', '?')} | {entry.get('n', 0)} | "
            f"{entry.get('distinct_issues', 0)} | {entry.get('success_rate', 0)} | "
            f"{entry.get('wilson_lb', 0)} |"
        )
    if not recommended:
        lines.append("| none | no cluster met the thresholds |  |  |  |  |  |")
    lines += ["", "### Untried available models", ""]
    lines += [f"- {model}" for model in untried[:10]] or ["- none"]
    lines += [
        "",
        "### Caveats",
        "",
        "- Expected-failure and control rows are excluded; pending rows are not in the denominator.",
        "- Subagent and session data is not tracked yet; clusters are coordinator tasks only.",
    ]
    return "\n".join(lines)


def _recommend_for_issue(args: argparse.Namespace) -> int:
    try:
        cache_issue = args.cache_issue or resolve_cache_issue(args.repo, create=False)
        if not cache_issue:
            print("{}")
            return 0
        cache = load_cache(args.repo, cache_issue)
        issue = json.loads(
            run_gh(
                "issue", "view", str(args.recommend_issue), "-R", args.repo,
                "--json", "title,body",
            )
        )
        kind = classify_issue(issue.get("title") or "", issue.get("body") or "")
        recommendation = recommendation_for(cache, "coordinator", kind)
        print(json.dumps(recommendation or {}, separators=(",", ":")))
    except Exception as error:
        print(f"warning: model recommendation unavailable: {error}", file=sys.stderr)
        print("{}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("ISSUE_REPOSITORY", ""))
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--since-days", type=int, default=90)
    parser.add_argument("--cache-issue", default="")
    parser.add_argument("--refresh-cache", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--available-models", default="")
    parser.add_argument("--recommend-issue", type=int, default=None)
    args = parser.parse_args(argv)

    if args.recommend_issue is not None:
        return _recommend_for_issue(args)
    if not args.repo:
        print("error: --repo is required (or set ISSUE_REPOSITORY)", file=sys.stderr)
        return 2

    available = load_available_models(args.available_models)
    try:
        observations = collect(args.repo, args.limit, args.since_days)
    except Exception as error:
        print(f"warning: could not collect action-run rows: {error}", file=sys.stderr)
        observations = []
    clusters = aggregate(observations)

    cache_issue = args.cache_issue or resolve_cache_issue(args.repo, create=args.refresh_cache)
    if args.refresh_cache:
        if cache_issue:
            cache = build_cache(clusters, args.since_days)
            if write_cache(args.repo, cache_issue, cache):
                print(
                    f"cache updated on issue #{cache_issue} "
                    f"({len(cache['clusters'])} clusters)",
                    file=sys.stderr,
                )
        else:
            print("warning: no cache issue available; cache not written", file=sys.stderr)

    if args.report:
        print(render_report(observations, clusters, available, cache_issue, args.since_days))
    else:
        issues = len({row["issue"] for row in observations})
        print(f"collected {len(observations)} run rows across {issues} issues", file=sys.stderr)
        for key in sorted(clusters):
            model = recommend(clusters[key])
            if model:
                print(f"{key}: {model}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
