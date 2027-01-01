"""Tests for update_progress_comment: gh is faked, real process spawning is forbidden."""

import json
import re

import pytest

import update_progress_comment as upc

REPO = "bacluc-agent/agent-todo"
HEADINGS = (
    "### Management summary",
    "### Design decisions",
    "### Open PR",
    "### Verification evidence",
    "### Action runs",
)
OLD_URL = "https://github.com/bacluc-agent/agent-runner/actions/runs/100"
RUN_URL = "https://github.com/bacluc-agent/agent-runner/actions/runs/200"
PR_URL = "https://github.com/bacluc-agent/agent-runner/pull/7"
FORK_PR_URL = "https://github.com/bacluc-agent/paratest/pull/1"


def _comment(comment_id, body, login="bacluc-agent", created_at="2026-09-26T20:00:00Z"):
    return {
        "id": comment_id,
        "html_url": f"https://github.com/{REPO}/issues/287#issuecomment-{comment_id}",
        "body": body,
        "user": {"login": login},
        "created_at": created_at,
    }


def _is_data_row(line):
    return line.startswith("| ") and not line.startswith("| Run") and not set(line) <= set("| -")


def _rows(body):
    return [line for line in body.split("\n") if _is_data_row(line)]


def _cells(row):
    """The five cells of a row; the empty last cell renders as '|  |'."""
    return [cell.strip() for cell in row.split("|")[1:-1]]


def _without_rows(body):
    return "\n".join(line for line in body.split("\n") if not _is_data_row(line))


def _body_with_rows(*rows):
    lines = upc.TEMPLATE.read_text(encoding="utf-8").split("\n")
    header = next(i for i, line in enumerate(lines) if line.startswith("| Run"))
    lines[header + 2 : header + 2] = list(rows)
    return "\n".join(lines)


def _no_subprocess(*args, **kwargs):
    raise AssertionError("test must not shell out")


class FakeGh:
    """Answers only the endpoints update_progress_comment uses; records every call."""

    def __init__(self, comments=(), login="bacluc-agent"):
        self.comments = list(comments)
        self.login = login
        self.calls = []
        self.written = []
        self.pagination_shape = "array"

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("api", "user"):
            return self.login + "\n"
        if args[0] == "api" and args[1] == "--paginate" and args[2].startswith("repos/"):
            if self.pagination_shape == "pages":
                return json.dumps([self.comments[:1], self.comments[1:]]) + "\n"
            return json.dumps(self.comments) + "\n"
        if args[:3] == ("api", "-X", "POST") and args[3].endswith("/comments"):
            body = self._body(args)
            comment = _comment(max([c["id"] for c in self.comments] + [0]) + 1, body)
            self.comments.append(comment)
            self.written.append(body)
            return json.dumps(comment) + "\n"
        if args[:3] == ("api", "-X", "PATCH") and "/issues/comments/" in args[3]:
            comment = next(c for c in self.comments if str(c["id"]) in args[3])
            body = self._body(args)
            comment["body"] = body
            self.written.append(body)
            return json.dumps(comment) + "\n"
        raise AssertionError(f"unexpected gh call: {args}")

    def _body(self, args):
        field = next(arg for arg in args if arg.startswith("body=@"))
        with open(field.removeprefix("body=@"), encoding="utf-8") as handle:
            return handle.read()

    @property
    def mutating_calls(self):
        return [call for call in self.calls if call[0] == "api" and call[1] == "-X"]

    @property
    def list_calls(self):
        return [call for call in self.calls if call[1:2] == ("--paginate",)]


@pytest.fixture
def fake_gh(monkeypatch):
    def install(comments=(), login="bacluc-agent"):
        gh = FakeGh(comments, login)
        monkeypatch.setattr(upc, "run_gh", gh)
        monkeypatch.setattr(upc.subprocess, "run", _no_subprocess)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        return gh

    return install


def _argv(*extra):
    return [
        "--issue",
        "287",
        "--repo",
        REPO,
        "--model",
        "opencode/big-pickle",
        "--run-url",
        RUN_URL,
        *extra,
    ]


class TestTemplate:
    def test_structure(self):
        lines = upc.TEMPLATE.read_text(encoding="utf-8").split("\n")
        assert lines[0] == "<!-- agent-progress -->"
        for heading in HEADINGS:
            assert lines.count(heading) == 1, heading
        positions = [lines.index(heading) for heading in HEADINGS]
        assert positions == sorted(positions)
        header = lines.index("| Run | Model | What happened | Result | Failure reason |")
        # Padding-agnostic: prettier pads the separator to the header column widths.
        assert re.match(r"^\|\s*-+(\s*\|\s*-+){4}\s*\|$", lines[header + 1]), lines[header + 1]
        details = lines.index("<details><summary>Context for subsequent runs</summary>")
        assert details > header and lines.index("</details>") > details

    def test_placeholders_cannot_pass_as_the_marker(self):
        for line in upc.TEMPLATE.read_text(encoding="utf-8").split("\n"):
            if line.startswith("<!-- agent-progress:"):
                assert "<!-- agent-progress -->" not in line


class TestFinish:
    def test_replaces_pending_row_and_keeps_everything_else(self, fake_gh, tmp_path):
        existing = _comment(
            333,
            _body_with_rows(
                f"| {OLD_URL} | opencode/big-pickle | no branch | ✅ completed |  |",
                f"| {RUN_URL} | opencode/big-pickle | run started | pending |  |",
            ),
        )
        gh = fake_gh([existing])
        output = tmp_path / "github-output.txt"

        assert (
            upc.main(
                _argv(
                    "--run-summary",
                    "second dispatch",
                    "--result",
                    "✅ completed",
                    "--mode",
                    "finish",
                    "--github-output",
                    str(output),
                )
            )
            == 0
        )

        assert [call[:4] for call in gh.mutating_calls] == [
            ("api", "-X", "PATCH", f"repos/{REPO}/issues/comments/333")
        ]
        assert len(gh.list_calls) == 1
        body = gh.written[0]
        assert body.count(RUN_URL) == 1
        assert _without_rows(body) == _without_rows(existing["body"])
        rows = _rows(body)
        assert [row.split("|")[1].strip() for row in rows] == [OLD_URL, RUN_URL]
        assert all(row.count("|") == 6 for row in rows)
        assert _cells(rows[1]) == [
            RUN_URL,
            "opencode/big-pickle",
            "second dispatch",
            "✅ completed",
            "",
        ]
        assert "comment_id=333" in output.read_text()

    def test_ensure_seeds_missing_canonical_comment_and_updates_it(self, fake_gh):
        gh = fake_gh()

        assert upc.main(_argv("--mode", "ensure")) == 0

        assert [call[:4] for call in gh.mutating_calls] == [
            ("api", "-X", "POST", f"repos/{REPO}/issues/287/comments"),
            ("api", "-X", "PATCH", f"repos/{REPO}/issues/comments/1"),
        ]
        assert len(gh.comments) == 1
        assert gh.comments[0]["body"].startswith(f"{upc.MARKER}\n")
        assert RUN_URL in gh.comments[0]["body"]
        assert len(gh.written) == 2

    def test_finish_never_seeds_missing_canonical_comment(self, fake_gh, capsys):
        gh = fake_gh()

        assert upc.main(_argv("--mode", "finish")) == 1

        assert gh.mutating_calls == []
        assert "finish mode will not create one" in capsys.readouterr().err

    def test_sets_open_pr_section_for_every_pr(self, fake_gh):
        gh = fake_gh([_comment(333, upc.TEMPLATE.read_text(encoding="utf-8"))])

        assert (
            upc.main(
                _argv(
                    "--result",
                    "✅ completed",
                    "--pr-url",
                    f"{FORK_PR_URL} {PR_URL}",
                    "--mode",
                    "finish",
                )
            )
            == 0
        )

        body = gh.written[0]
        section = body.split("### Open PR\n")[1].split("\n### ")[0]
        assert section.strip().split("\n") == [FORK_PR_URL, PR_URL]
        assert "the workflow replaces this line" not in body

    def test_reports_no_pr_when_no_pr_url(self, fake_gh):
        gh = fake_gh([_comment(333, upc.TEMPLATE.read_text(encoding="utf-8"))])

        assert upc.main(_argv("--result", "✅ completed", "--pr-url", "", "--mode", "finish")) == 0

        body = gh.written[0]
        assert body.split("### Open PR\n")[1].split("\n### ")[0].strip() == "none - this run pushed no pull request"

    def test_finish_does_not_create_comment_when_missing(self, fake_gh, capsys):
        gh = fake_gh(
            [_comment(999, "unrelated", login="someone-else", created_at="2026-09-27T00:00:00Z")]
        )

        assert upc.main(_argv("--result", "⚠️ failed (coordinator exit failure)", "--mode", "finish")) == 1
        assert gh.mutating_calls == []
        assert "finish mode will not create one" in capsys.readouterr().err


class TestEnsure:
    def test_ensure_and_finish_reuse_owned_marker_despite_newer_foreign_comments(self, fake_gh):
        mine = _comment(333, upc.TEMPLATE.read_text(encoding="utf-8"))
        gh = fake_gh([mine])

        assert upc.main(_argv("--mode", "ensure")) == 0
        gh.comments.extend(
            [
                _comment(444, upc.MARKER, login="someone-else", created_at="2026-09-27T00:00:00Z"),
                _comment(555, "status without marker", created_at="2026-09-28T00:00:00Z"),
            ]
        )
        assert upc.main(_argv("--mode", "finish", "--result", "completed")) == 0

        assert [call[:4] for call in gh.mutating_calls] == [
            ("api", "-X", "PATCH", f"repos/{REPO}/issues/comments/333")
        ] * 2
        assert len(_rows(mine["body"])) == 1

    def test_never_duplicates_an_existing_marker_comment(self, fake_gh, tmp_path):
        mine = _comment(
            333,
            _body_with_rows(f"| {OLD_URL} | opencode/big-pickle | no branch | ✅ completed |  |"),
        )
        foreign = _comment(
            111,
            "<!-- agent-progress -->\n\nnot mine",
            login="someone-else",
            created_at="2026-09-26T23:00:00Z",
        )
        human = _comment(
            222, "please also update the readme", login="BacLuc", created_at="2026-09-26T22:00:00Z"
        )
        gh = fake_gh([mine, foreign, human])
        output = tmp_path / "github-output.txt"

        assert upc.main(_argv("--mode", "ensure", "--github-output", str(output))) == 0

        assert [call[:4] for call in gh.mutating_calls] == [
            ("api", "-X", "PATCH", f"repos/{REPO}/issues/comments/333")
        ]
        assert len(gh.list_calls) == 1
        body = gh.written[0]
        assert _without_rows(body) == _without_rows(mine["body"])
        assert [_cells(row) for row in _rows(body)] == [
            [OLD_URL, "opencode/big-pickle", "no branch", "✅ completed", ""],
            [RUN_URL, "opencode/big-pickle", "run started", "pending", ""],
        ]
        assert len(gh.comments) == 3
        assert output.read_text() == f"comment_id=333\ncomment_url={mine['html_url']}\n"

    def test_pending_row_of_the_same_run_is_replaced_not_duplicated(self, fake_gh):
        mine = _comment(
            333,
            _body_with_rows(f"| {RUN_URL} | opencode/older-model | run started | pending |  |"),
        )
        gh = fake_gh([mine])

        assert upc.main(_argv("--mode", "ensure")) == 0

        assert [call[2] for call in gh.mutating_calls] == ["PATCH"]
        rows = [_cells(row) for row in _rows(gh.written[0])]
        assert [row[0] for row in rows] == [RUN_URL]
        assert rows[0] == [RUN_URL, "opencode/big-pickle", "run started", "pending", ""]

    def test_empty_model_ensure_row_is_replaced_by_the_finish_step(self, fake_gh):
        gh = fake_gh([_comment(333, upc.TEMPLATE.read_text(encoding="utf-8"))])
        args = ["--issue", "287", "--repo", REPO, "--run-url", RUN_URL]

        assert upc.main([*args, "--model", "", "--mode", "ensure"]) == 0
        assert [_cells(row) for row in _rows(gh.written[0])] == [
            [RUN_URL, "", "run started", "pending", ""]
        ]

        assert (
            upc.main([*args, "--model", "opencode/big-pickle", "--result", "✅ completed", "--mode", "finish"])
            == 0
        )
        assert [_cells(row) for row in _rows(gh.written[-1])] == [
            [RUN_URL, "opencode/big-pickle", "run started", "✅ completed", ""]
        ]

    def test_writes_nothing_when_the_run_row_is_already_recorded(self, fake_gh, tmp_path):
        mine = _comment(
            333,
            _body_with_rows(upc._row(RUN_URL, "opencode/big-pickle", "", "", "")),
        )
        gh = fake_gh([mine])
        output = tmp_path / "github-output.txt"

        assert upc.main(_argv("--mode", "ensure", "--github-output", str(output))) == 0

        assert gh.mutating_calls == []
        assert gh.written == []
        assert output.read_text() == f"comment_id=333\ncomment_url={mine['html_url']}\n"

    def test_does_not_post_when_no_owned_marker_comment(self, fake_gh, tmp_path):
        gh = fake_gh([_comment(999, "unrelated", login="someone-else")])
        output = tmp_path / "github-output.txt"

        assert upc.main(_argv("--mode", "ensure", "--github-output", str(output))) == 1

        assert gh.mutating_calls == []
        assert not output.exists()

    def test_pagination_uses_newest_owned_marker_and_excludes_foreign_marker(self, fake_gh):
        older = _comment(333, upc.TEMPLATE.read_text(encoding="utf-8"), created_at="2026-09-26T20:00:00Z")
        newer = _comment(444, upc.TEMPLATE.read_text(encoding="utf-8"), created_at="2026-09-27T20:00:00Z")
        foreign = _comment(555, upc.TEMPLATE.read_text(encoding="utf-8"), login="someone-else", created_at="2026-09-28T20:00:00Z")
        gh = fake_gh([older, newer, foreign])
        gh.pagination_shape = "pages"

        assert upc.main(_argv("--mode", "ensure")) == 0

        assert gh.mutating_calls[0][3] == f"repos/{REPO}/issues/comments/444"
        assert all("555" not in call for call in gh.mutating_calls)

    def test_updates_use_file_form_field(self, fake_gh):
        mine = _comment(333, upc.TEMPLATE.read_text(encoding="utf-8"))
        gh = fake_gh([mine])

        assert upc.main(_argv("--mode", "ensure")) == 0

        patch = gh.mutating_calls[0]
        assert "-F" in patch
        assert any(argument.startswith("body=@") for argument in patch)
        assert "-f" not in patch


class TestErrors:
    def test_missing_repo_exits_1(self, fake_gh, monkeypatch):
        fake_gh()
        monkeypatch.delenv("ISSUE_REPOSITORY", raising=False)

        assert upc.main(["--issue", "287", "--run-url", RUN_URL, "--mode", "ensure"]) == 1

    def test_gh_failure_exits_1(self, monkeypatch):
        def boom(*args):
            raise upc.subprocess.CalledProcessError(1, ["gh", *args])

        monkeypatch.setattr(upc, "run_gh", boom)

        assert upc.main(_argv("--mode", "ensure")) == 1


def test_coordinator_and_subagents_receive_canonical_progress_policy():
    root = upc.TEMPLATE.parent.parent
    workflow = (root / '.github/workflows/opencode.yml').read_text(encoding='utf-8')
    policy = (root / 'scripts/progress-reporting.txt').read_text(encoding='utf-8')
    assert '$(cat "$RUNNER_TEMP/agent-runner/scripts/progress-reporting.txt")' in workflow
    assert "ref: ${{ github.sha }}" in workflow
    assert "token: ${{ github.token }}" in workflow
    assert 'newest issue comment authored by the authenticated user' in policy
    assert 'Never create another marked or unmarked progress or status comment' in policy
    assert 'including per run, per step, per milestone, or by a subagent' in policy
    assert 'Post a separate comment ONLY as a short reply to a human comment' in policy
    assert 'Pass these rules verbatim into every subagent prompt' in policy


def test_human_feedback_is_checked_before_finishing_progress():
    workflow = (upc.TEMPLATE.parent.parent / '.github/workflows/opencode.yml').read_text(encoding='utf-8')
    result = workflow.split('- name: Post run-result comment', 1)[1]
    assert result.index('last_human_comment=$(gh issue view') < result.index('--mode finish')
    assert result.index('--mode finish') < result.index('gh issue comment "$ISSUE_NUMBER"')
    assert 'actor=$(gh api user --jq .login)' in result
    assert result.count('.author.login != \\\"$actor\\\"') == 3


def test_human_feedback_is_requeried_against_pre_update_baseline():
    workflow = (upc.TEMPLATE.parent.parent / '.github/workflows/opencode.yml').read_text(encoding='utf-8')
    result = workflow.split('- name: Post run-result comment', 1)[1]
    assert 'progress_baseline=' in result
    assert result.index('progress_baseline=') < result.index('--mode finish')
    assert result.index('--mode finish') < result.rindex('last_human_comment=$(gh issue view')
    assert '[[ "$last_human_comment" > "$progress_baseline" ]]' in result
