"""Tests for model_task_clusters: gh is faked, real process spawning is forbidden."""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import model_task_clusters as mtc

REPO = "bacluc-agent/agent-todo"
RUN_URL = "https://github.com/bacluc-agent-org/agent-runner-2/actions/runs/42"


def observation(issue=1, kind="bugfix", model="opencode/big-pickle", outcome="success"):
    return {
        "issue": issue,
        "kind": kind,
        "agent": "coordinator",
        "model": model,
        "run_url": f"https://github.com/bacluc-agent-org/agent-runner-2/actions/runs/{issue}",
        "outcome": outcome,
        "summary": "",
        "failure_reason": "",
    }


def comment(comment_id, body, login="bacluc-agent", created_at="2026-09-26T20:00:00Z"):
    return {
        "id": comment_id,
        "body": body,
        "user": {"login": login},
        "created_at": created_at,
    }


class FakeGh:
    def __init__(self, search_items=(), cache_search_items=(), comments=None, cache_body=None, issue=None):
        self.search_items = list(search_items)
        self.cache_search_items = list(cache_search_items)
        self.comments = comments or {}
        self.cache_body = cache_body
        self.issue = issue or {}
        self.login = "bacluc-agent"
        self.calls = []
        self.written = []
        self.fail = False
        self.create_label_fails = False

    def __call__(self, *args):
        self.calls.append(args)
        if self.fail:
            raise subprocess.CalledProcessError(1, ["gh", *args])
        if args[:2] == ("api", "user"):
            return self.login + "\n"
        if args[0] == "api" and args[1].startswith("search/issues"):
            if "in%3Atitle" in args[1]:
                return json.dumps({"items": self.cache_search_items}) + "\n"
            return json.dumps({"items": self.search_items}) + "\n"
        if args[:2] == ("api", "--paginate"):
            number = int(__import__("re").search(r"/issues/(\d+)/comments", args[2]).group(1))
            return json.dumps(self.comments.get(number, [])) + "\n"
        if args[0] == "issue" and args[1] == "view":
            if args[args.index("--json") + 1] == "body":
                return json.dumps(self.cache_body) + "\n"
            return json.dumps(self.issue) + "\n"
        if args[0] == "issue" and args[1] == "create":
            if self.create_label_fails and "--label" in args:
                raise subprocess.CalledProcessError(1, ["gh", *args])
            return "https://github.com/bacluc-agent/agent-todo/issues/901\n"
        if args[0] == "issue" and args[1] == "edit":
            path = args[args.index("--body-file") + 1]
            self.written.append(Path(path).read_text())
            return ""
        raise AssertionError(f"unexpected gh call: {args}")


@pytest.fixture
def fake_gh(monkeypatch):
    def install(**kwargs):
        gh = FakeGh(**kwargs)
        monkeypatch.setattr(mtc, "run_gh", gh)
        monkeypatch.setattr(subprocess, "run", _no_subprocess)
        return gh

    return install


def _no_subprocess(*args, **kwargs):
    raise AssertionError("test must not shell out")


def _row(url, model="opencode/big-pickle", summary="run", result="✅ completed", reason=""):
    return f"| {url} | {model} | {summary} | {result} | {reason} |"


def _body(*rows):
    return "\n".join(
        ["<!-- agent-progress -->", "### Action runs", "", "| Run | Model | What happened | Result | Failure reason |", "| --- | --- | --- | --- | --- |", *rows]
    )


class TestClassifyIssue:
    def test_kind_priority_beats_title_position(self):
        assert mtc.classify_issue("Add docs for the config", "") == "docs"
        assert mtc.classify_issue("Improve wording", "This is a security vulnerability") == "security"
        assert mtc.classify_issue("Fix the flaky test", "") == "test"
        assert mtc.classify_issue("Something unrelated", "") == "other"

    def test_title_wins_inside_one_kind(self):
        assert mtc.classify_issue("Docs update", "fix a bug in the parser") == "docs"

    def test_details_and_implementation_sections_are_ignored(self):
        body = (
            "## Goal\nNothing relevant here.\n"
            "<details><summary>Extra</summary>security vulnerability details</details>\n"
            "## How to implement\nfix the bug and deploy it"
        )
        assert mtc.classify_issue("Update readme", body) == "docs"
        assert mtc.classify_issue("Update the parser", body) == "other"

    def test_word_boundaries(self):
        assert mtc.classify_issue("Prefix the output", "") == "other"


class TestClassifyResult:
    @pytest.mark.parametrize(
        ("result", "summary", "expected"),
        [
            ("", "", "pending"),
            ("pending", "run started", "pending"),
            ("in progress", "", "pending"),
            ("running", "", "pending"),
            ("run started", "", "pending"),
            ("✅ completed", "", "success"),
            ("success (74 passed)", "", "success"),
            ("done", "", "success"),
            ("❌ failed (coordinator exit 1)", "", "failure"),
            ("fatal error", "", "failure"),
            ("cancelled", "", "failure"),
            ("blocked", "", "failure"),
            ("⚠️ timeout (coordinator exit 124)", "", "failure"),
            ("weird", "", "unknown"),
            ("❌ failed", "expected failure control", "unknown"),
            ("❌ failed", "not claimed as testing", "unknown"),
            ("❌ failed", "reproduction of the reported bug", "unknown"),
        ],
    )
    def test_matrix(self, result, summary, expected):
        assert mtc.classify_result(result, summary) == expected


class TestNormalizeModel:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("opencode/big-pickle", "opencode/big-pickle"),
            ("`opencode/mimo-v2.5-free`", "opencode/mimo-v2.5-free"),
            ("big-pickle", "opencode/big-pickle"),
            ("opencode/hy4-flash-free (dispatch)", "opencode/hy4-flash-free"),
            ("n/a", None),
            ("—", None),
            ("ci.yml", None),
            ("workflow default", None),
            ("automatic push", None),
            ("prior agent run", None),
            ("", None),
        ],
    )
    def test_aliases_and_rejections(self, raw, expected):
        assert mtc.normalize_model(raw) == expected


class TestRunUrl:
    def test_canonical_urls(self):
        base = "https://github.com/bacluc-agent-org/agent-runner-2/actions/runs/49130824949"
        assert mtc.normalize_run_url(f"{base}/job/123") == base
        assert (
            mtc.normalize_run_url("https://github.com/bacluc-agent/agent-runner/actions/runs/7")
            == "https://github.com/bacluc-agent/agent-runner/actions/runs/7"
        )

    def test_rejects_other_repositories_and_non_urls(self):
        assert mtc.normalize_run_url("https://github.com/bacluc-agent/ecamp3/actions/runs/7") is None
        assert mtc.normalize_run_url("not a url") is None


class TestParseRows:
    def test_dedupes_last_row_and_unescapes_pipes(self):
        body = _body(
            f"| {RUN_URL}/job/9 | opencode/big-pickle | first try | pending |  |",
            f"| {RUN_URL} | opencode/big-pickle | success \\| control | ✅ completed |  |",
            "| https://example.com | opencode/big-pickle | ignored | ✅ completed |  |",
            "| https://github.com/bacluc-agent/agent-runner-2/actions/runs/43 | n/a | ignored | ✅ completed |  |",
        )
        rows = mtc.parse_progress_rows(body, 7, "bugfix")
        assert rows == [
            {
                "issue": 7,
                "kind": "bugfix",
                "agent": "coordinator",
                "model": "opencode/big-pickle",
                "run_url": RUN_URL,
                "outcome": "success",
                "summary": "success | control",
                "failure_reason": "",
            }
        ]

    def test_missing_table(self):
        assert mtc.parse_progress_rows("<!-- agent-progress -->\nno table", 1, "bugfix") == []


class TestWilson:
    @pytest.mark.parametrize(
        ("successes", "n", "expected"),
        [(0, 0, 0.0), (0, 5, 0.0), (3, 5, 0.231), (5, 5, 0.566), (10, 10, 0.722)],
    )
    def test_known_values(self, successes, n, expected):
        assert mtc.wilson_lower_bound(successes, n) == pytest.approx(expected, abs=0.001)


class TestAggregate:
    def test_clusters_and_thresholds(self):
        rows = []
        for number in range(1, 7):
            rows.append(observation(number, "bugfix", "opencode/big-pickle", "success"))
        for number in range(10, 15):
            rows.append(observation(number, "bugfix", "opencode-go-openai/qwen3.8-max", "success"))
        rows.append(observation(20, "bugfix", "opencode/nemotron-3-ultra-free", "pending"))

        clusters = mtc.aggregate(rows)

        assert set(clusters) == {"coordinator:bugfix", "coordinator:*", "*:*"}
        bugfix = clusters["coordinator:bugfix"]
        assert bugfix["n"] == 11
        assert bugfix["distinct_issues"] == 11
        assert [model["model"] for model in bugfix["models"]] == [
            "opencode/big-pickle",
            "opencode-go-openai/qwen3.8-max",
        ]
        assert mtc.recommend(bugfix) == "opencode/big-pickle"
        assert mtc.recommend(clusters["*:*"]) == "opencode/big-pickle"

    def test_insufficient_sample_is_not_recommended(self):
        clusters = mtc.aggregate(
            [observation(number, "docs", "opencode/big-pickle") for number in range(1, 4)]
        )
        assert mtc.recommend(clusters["coordinator:docs"]) is None

    def test_paid_model_preferred_only_when_free_is_ineligible(self):
        rows = [
            observation(number, "config", "opencode/big-pickle")
            for number in range(1, 3)
        ] + [
            observation(number, "config", "opencode-go-openai/qwen3.8-max")
            for number in range(10, 15)
        ]
        assert mtc.recommend(mtc.aggregate(rows)["coordinator:config"]) == (
            "opencode-go-openai/qwen3.8-max"
        )


def _cache(**clusters):
    return {
        "version": mtc.CACHE_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": 90,
        "clusters": clusters,
    }


def _cluster(model="opencode/big-pickle", n=6, distinct_issues=3, wilson_lb=0.61):
    return {
        "agent": "coordinator",
        "kind": "bugfix",
        "recommended": model,
        "cost_tier": mtc.cost_tier(model),
        "n": n,
        "distinct_issues": distinct_issues,
        "success_rate": 1.0,
        "wilson_lb": wilson_lb,
        "models": [
            {
                "model": model,
                "n": n,
                "distinct_issues": distinct_issues,
                "success_rate": 1.0,
                "wilson_lb": wilson_lb,
                "cost_tier": mtc.cost_tier(model),
            }
        ],
    }


class TestRecommendationFor:
    def test_rejects_cached_recommendation_without_eligible_model(self):
        cache = _cache(
            **{
                "*:*": {
                    "recommended": "opencode/big-pickle",
                    "models": [],
                }
            }
        )
        assert mtc.recommendation_for(cache) is None

    @pytest.mark.parametrize(
        "metrics",
        [
            {"n": 4, "distinct_issues": 3, "wilson_lb": 0.9},
            {"n": 5, "distinct_issues": 2, "wilson_lb": 0.9},
            {"n": 5, "distinct_issues": 3, "wilson_lb": 0.49},
            {"n": "5", "distinct_issues": 3, "wilson_lb": 0.9},
            {"n": 5, "distinct_issues": None, "wilson_lb": 0.9},
            {"n": 5, "distinct_issues": 3, "wilson_lb": "0.9"},
        ],
    )
    def test_rejects_failed_or_malformed_metrics(self, metrics):
        model = {"model": "opencode/big-pickle", **metrics}
        cache = _cache(**{"*:*": {"recommended": model["model"], "models": [model]}})
        assert mtc.recommendation_for(cache) is None

    def test_uses_eligible_free_model_before_paid_cached_recommendation(self):
        paid = {
            "model": "openai/gpt-5",
            "n": 8,
            "distinct_issues": 4,
            "wilson_lb": 0.8,
        }
        free = {
            "model": "opencode/mimo-v2.5-free",
            "n": 5,
            "distinct_issues": 3,
            "wilson_lb": 0.51,
        }
        cache = _cache(
            **{
                "*:*": {
                    "recommended": paid["model"],
                    "models": [paid, free],
                }
            }
        )
        assert mtc.recommendation_for(cache)["model"] == free["model"]

    def test_fallback_hierarchy(self):
        cache = _cache(**{"*:*": _cluster("opencode/nemotron-3-ultra-free")})
        result = mtc.recommendation_for(cache, "coordinator", "bugfix")
        assert result["cluster"] == "*:*"
        assert result["kind"] == "bugfix"
        assert result["model"] == "opencode/nemotron-3-ultra-free"
        assert "final runs" in result["note"]

        cache = _cache(**{"coordinator:*": _cluster("opencode/big-pickle")})
        assert mtc.recommendation_for(cache, "coordinator", "docs")["cluster"] == "coordinator:*"

        cache = _cache(**{"coordinator:docs": _cluster("opencode/big-pickle")})
        assert mtc.recommendation_for(cache, "coordinator", "docs")["cluster"] == "coordinator:docs"

    def test_stale_or_malformed_cache_is_ignored(self):
        stale = _cache(**{"*:*": _cluster()})
        stale["generated_at"] = "2020-01-01T00:00:00Z"
        assert mtc.recommendation_for(stale) is None
        assert mtc.recommendation_for({"version": 99, "clusters": {}}) is None
        assert mtc.recommendation_for({"version": 1, "generated_at": "nope", "clusters": {}}) is None
        assert mtc.recommendation_for({"version": 1, "clusters": []}) is None


class TestBuildCache:
    def test_entry_uses_the_recommended_model_stats(self):
        rows = [observation(number, "bugfix", "opencode/big-pickle") for number in range(1, 7)] + [
            observation(number, "bugfix", "opencode-go-openai/qwen3.8-max") for number in range(10, 15)
        ]
        cache = mtc.build_cache(mtc.aggregate(rows), 90)
        assert cache["version"] == mtc.CACHE_VERSION
        assert set(cache["clusters"]) == {"coordinator:bugfix", "coordinator:*", "*:*"}
        entry = cache["clusters"]["coordinator:bugfix"]
        assert entry["recommended"] == "opencode/big-pickle"
        assert (entry["n"], entry["distinct_issues"], entry["wilson_lb"]) == (6, 6, 0.61)
        assert entry["cost_tier"] == "free"
        assert len(entry["models"]) == 2

    def test_ineligible_clusters_are_omitted(self):
        clusters = mtc.aggregate([observation(1, "docs", "opencode/big-pickle")])
        assert mtc.build_cache(clusters, 90)["clusters"] == {}


class TestCacheIo:
    def test_resolve_creates_with_label_fallback(self, fake_gh):
        gh = fake_gh()
        gh.create_label_fails = True
        assert mtc.resolve_cache_issue(REPO, create=True) == "901"
        creates = [call for call in gh.calls if call[:2] == ("issue", "create")]
        assert "--label" in creates[0]
        assert "--label" not in creates[1]

    def test_resolve_existing_title_and_env_override(self, fake_gh, monkeypatch):
        fake_gh(cache_search_items=[{"number": 900, "title": mtc.CACHE_TITLE}])
        assert mtc.resolve_cache_issue(REPO) == "900"
        monkeypatch.setenv("MODEL_TASK_CLUSTERS_CACHE_ISSUE", "123")
        assert mtc.resolve_cache_issue(REPO) == "123"

    def test_write_cache_compact_json(self, fake_gh):
        gh = fake_gh()
        cache = _cache(**{"*:*": _cluster()})
        assert mtc.write_cache(REPO, "900", cache) is True
        assert gh.written == [json.dumps(cache, separators=(",", ":"))]

    def test_oversize_cache_is_not_written(self, fake_gh):
        gh = fake_gh()
        cache = _cache(**{"*:*": _cluster()})
        cache["padding"] = "x" * mtc.CACHE_BODY_LIMIT
        assert mtc.write_cache(REPO, "900", cache) is False
        assert gh.written == []

    def test_load_cache_degrades_to_empty(self, fake_gh):
        gh = fake_gh(cache_body={"version": 1, "clusters": {}})
        assert mtc.load_cache(REPO, "900") == {"version": 1, "clusters": {}}
        gh.fail = True
        assert mtc.load_cache(REPO, "900") == {}


class TestReport:
    def test_headings_recommendations_and_untried(self):
        rows = [observation(number) for number in range(1, 4)] * 2
        clusters = mtc.aggregate(rows)
        report = mtc.render_report(
            rows,
            clusters,
            ["opencode/big-pickle", "opencode/mimo-v2.5-free", "openai/gpt-4o-mini"],
            "900",
            30,
        )
        assert "## Model and task analysis" in report
        assert "### Recommendations" in report
        assert "### Untried available models" in report
        assert "coordinator:bugfix" in report
        assert "opencode/mimo-v2.5-free" in report
        assert "openai/gpt-4o-mini" in report
        assert "opencode/big-pickle\n" not in report.split("### Untried")[1]
        assert "#900" in report
        assert "last 30 days" in report

    def test_empty_dataset(self):
        report = mtc.render_report([], {}, [], None, 90)
        assert "no cluster met the thresholds" in report
        assert "- none" in report


class TestCollect:
    def test_searches_and_reads_newest_own_marker_comment(self, fake_gh):
        body = _body(_row(RUN_URL))
        gh = fake_gh(
            search_items=[
                {"number": 7, "title": "Fix a bug", "body": "## Goal\nfix it", "labels": []},
                {"number": 8, "title": "PR", "body": "", "labels": [], "pull_request": {}},
                {
                    "number": 9,
                    "title": "Cache issue",
                    "body": "",
                    "labels": [{"name": mtc.CACHE_LABEL}],
                },
                {"number": 10, "title": "Only foreign comments", "body": "", "labels": []},
            ],
            comments={
                7: [
                    comment(1, body, created_at="2026-09-25T00:00:00Z"),
                    comment(2, _body(_row(RUN_URL, result="pending")), created_at="2026-09-26T00:00:00Z"),
                    comment(3, body, login="someone-else", created_at="2026-09-27T00:00:00Z"),
                ],
                10: [comment(4, body, login="someone-else")],
            },
        )
        rows = mtc.collect(REPO, limit=100, since_days=90)
        assert [row["issue"] for row in rows] == [7]
        assert rows[0]["kind"] == "bugfix"
        assert rows[0]["outcome"] == "pending"
        assert not [call for call in gh.calls if "/issues/8/" in call[-1]]

    def test_partial_failure_warns_and_continues(self, fake_gh, capsys, monkeypatch):
        def broken(repo, number):
            raise subprocess.CalledProcessError(1, ["gh"])

        fake_gh(search_items=[{"number": 7, "title": "Fix", "body": "", "labels": []}])
        monkeypatch.setattr(mtc, "_load_comments", broken)
        assert mtc.collect(REPO) == []
        assert "skipping issue #7" in capsys.readouterr().err


class TestCli:
    def test_recommend_issue_prints_one_json_line(self, fake_gh, capsys, monkeypatch):
        fake_gh(
            cache_search_items=[{"number": 900, "title": mtc.CACHE_TITLE}],
            cache_body=_cache(**{"coordinator:bugfix": _cluster()}),
            issue={"title": "Fix a bug", "body": "fix it"},
        )
        monkeypatch.delenv("MODEL_TASK_CLUSTERS_CACHE_ISSUE", raising=False)
        assert mtc.main(["--repo", REPO, "--recommend-issue", "7"]) == 0
        lines = capsys.readouterr().out.strip().split("\n")
        assert len(lines) == 1
        payload = json.loads(lines[0])
        assert payload["model"] == "opencode/big-pickle"
        assert payload["cluster"] == "coordinator:bugfix"

    def test_recommend_issue_never_fails(self, fake_gh, capsys):
        gh = fake_gh()
        gh.fail = True
        assert mtc.main(["--repo", REPO, "--recommend-issue", "7"]) == 0
        assert capsys.readouterr().out.strip() == "{}"

    def test_report_goes_to_stdout(self, fake_gh, capsys):
        fake_gh(
            search_items=[{"number": 7, "title": "Fix a bug", "body": "", "labels": []}],
            comments={7: [comment(1, _body(_row(RUN_URL)))]},
        )
        assert mtc.main(["--repo", REPO, "--limit", "10", "--since-days", "30", "--report"]) == 0
        out = capsys.readouterr().out
        assert out.startswith("## Model and task analysis")
        assert "http" not in out.split("### Recommendations")[0]
