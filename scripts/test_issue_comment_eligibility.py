import json
import tempfile

import issue_comment_eligibility


def comment(login, created_at, body, *, user_type="User"):
    return {
        "user": {"login": login, "type": user_type},
        "created_at": created_at,
        "body": body,
    }


def run(comments, after="2026-12-01T00:00:00Z", expected_status=0):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8") as source:
        json.dump(comments, source)
        source.flush()
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8") as output:
            assert (
                issue_comment_eligibility.main(
                    [
                        "--comments",
                        source.name,
                        "--after",
                        after,
                        "--agent-login",
                        "agent-user",
                        "--output",
                        output.name,
                    ]
                )
                == expected_status
            )
            output.seek(0)
            return json.load(output)


def test_filters_feedback_after_refinement():
    assert run(
        [
            comment("human", "2026-11-30T23:59:59Z", "old"),
            comment("human", "2026-12-01T00:00:00Z", "same timestamp"),
            comment("human", "2026-12-01T00:00:01Z", "keep"),
        ]
    ) == [comment("human", "2026-12-01T00:00:01Z", "keep")]


def test_excludes_agent_bots_and_progress_comments():
    assert run(
        [
            comment("agent-user", "2026-12-01T00:00:01Z", "agent"),
            comment("github-actions[bot]", "2026-12-01T00:00:02Z", "bot"),
            comment("human", "2026-12-01T00:00:03Z", "<!-- agent-progress -->\nrun"),
            comment("human", "2026-12-01T00:00:04Z", "keep"),
        ]
    ) == [comment("human", "2026-12-01T00:00:04Z", "keep")]


def test_normalizes_empty_and_multi_page_slurped_json():
    assert run([], expected_status=1) == []
    assert run(
        [
            [comment("human", "2026-12-01T00:00:01Z", "first")],
            [],
            [comment("human", "2026-12-01T00:00:02Z", "second")],
        ]
    ) == [
        comment("human", "2026-12-01T00:00:01Z", "first"),
        comment("human", "2026-12-01T00:00:02Z", "second"),
    ]


def test_no_feedback_returns_one():
    with tempfile.NamedTemporaryFile("w", encoding="utf-8") as source:
        source.write("null")
        source.flush()
        assert (
            issue_comment_eligibility.main(
                [
                    "--comments",
                    source.name,
                    "--after",
                    "",
                    "--agent-login",
                    "agent-user",
                    "--output",
                    source.name,
                ]
            )
            == 1
        )
