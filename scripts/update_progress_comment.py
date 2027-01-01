#!/usr/bin/env python3
"""Keep the single agent progress comment on an issue up to date — stdlib only, no new dependencies."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MARKER = "<!-- agent-progress -->"
TEMPLATE = Path(__file__).with_name("progress-comment-template.md")
BODY_LIMIT = 65536


def run_gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def _cell(value: str) -> str:
    """One table cell: no line breaks, no pipe that would split the row."""
    return " ".join(value.split()).replace("|", "\\|")


def _row(run_url: str, model: str, summary: str, result: str, failure_reason: str) -> str:
    """One run row. An empty result is the pending row of a dispatch that is still running."""
    cells = [
        _cell(run_url),
        _cell(model),
        _cell(summary or "run started"),
        _cell(result or "pending"),
        _cell(failure_reason),
    ]
    return "| " + " | ".join(cells) + " |"


def upsert_row(lines: list[str], row: str) -> None:
    """Insert or replace the row of this run URL, keeping the other rows in order.

    Data rows are the '| ' lines right below the table header; that range ends at the
    first line that is not a table row, so the <details> block is never touched.
    """
    header = next((i for i, line in enumerate(lines) if line.startswith("| Run")), None)
    if header is None:
        raise ValueError(f"no '### Action runs' table header in the comment body ({MARKER})")
    start, end = header + 2, header + 2
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    run_url = _cell(row.removeprefix("| ").split(" | ")[0])
    matches = [
        index
        for index in range(start, end)
        if _cell(lines[index].removeprefix("| ").split(" | ")[0]) == run_url
    ]
    if matches:
        lines[matches[0]] = row
        for index in reversed(matches[1:]):
            del lines[index]
        return
    lines.insert(end, row)


def set_open_pr(lines: list[str], pr_urls: list[str]) -> None:
    """Replace the whole '### Open PR' section with one bare pull request URL per line."""
    start = lines.index("### Open PR")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")),
        len(lines),
    )
    values = pr_urls or ["none - this run pushed no pull request"]
    lines[start + 1 : end] = ["", *values, ""]


def authenticated_login() -> str:
    return run_gh("api", "user", "--jq", ".login").strip()


def list_comments(issue: str, repo: str) -> list[dict]:
    comments = json.loads(
        run_gh("api", "--paginate", f"repos/{repo}/issues/{issue}/comments?per_page=100")
    )
    if comments and isinstance(comments[0], list):
        comments = [comment for page in comments for comment in page]
    return comments


def find_comment(issue: str, repo: str, comments: list[dict] | None = None) -> dict | None:
    """The newest marker comment of the authenticated user, or None.

    gh merges the paginated pages into one array; older versions print one array per
    page, so flatten that shape too. A foreign marker comment is never ours to edit.
    """
    login = authenticated_login()
    comments = list_comments(issue, repo) if comments is None else comments
    return max(
        (
            comment
            for comment in comments
            if (comment.get("user") or {}).get("login") == login
            and MARKER in (comment.get("body") or "")
        ),
        key=lambda comment: (comment.get("created_at", ""), int(comment.get("id", 0))),
        default=None,
    )


def seed_comment(repo: str, issue: str, body: str) -> dict:
    """Create the initial canonical comment from the repository template."""
    with tempfile.NamedTemporaryFile(
        "w", suffix=".md", encoding="utf-8", newline="", delete=False
    ) as handle:
        handle.write(body)
        path = handle.name
    try:
        return json.loads(
            run_gh(
                "api",
                "-X",
                "POST",
                f"repos/{repo}/issues/{issue}/comments",
                "-F",
                f"body=@{path}",
            )
        )
    finally:
        os.unlink(path)


def send_comment(repo: str, issue: str, body: str, comment_id: str) -> dict:
    """Replace the canonical comment body from a temp file.

    -F, not -f: -f is --raw-field and would send the literal '@<file>' string, which
    replaces the comment body with that text.
    """
    with tempfile.NamedTemporaryFile(
        "w", suffix=".md", encoding="utf-8", newline="", delete=False
    ) as handle:
        handle.write(body)
        path = handle.name
    try:
        size = len(body.encode())
        if size > BODY_LIMIT:
            print(
                f"warning: comment body is {size} bytes, over the {BODY_LIMIT} byte limit",
                file=sys.stderr,
            )
        return json.loads(
            run_gh(
                "api",
                "-X",
                "PATCH",
                f"repos/{repo}/issues/comments/{comment_id}",
                "-F",
                f"body=@{path}",
            )
        )
    finally:
        os.unlink(path)


def write_outputs(output_file: str, comment: dict) -> None:
    """Print the comment outputs and append them to the step output file."""
    outputs = f"comment_id={comment['id']}\ncomment_url={comment['html_url']}\n"
    sys.stdout.write(outputs)
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(outputs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue", required=True)
    parser.add_argument("--repo", default=os.environ.get("ISSUE_REPOSITORY", ""))
    parser.add_argument("--model", default="")
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--run-summary", default="")
    parser.add_argument("--result", default="")
    parser.add_argument("--failure-reason", default="")
    parser.add_argument("--pr-url", default="")
    parser.add_argument("--mode", choices=("ensure", "finish"), required=True)
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    args = parser.parse_args(argv)

    if not args.repo:
        print("error: --repo is required (or set ISSUE_REPOSITORY)", file=sys.stderr)
        return 1
    try:
        template = TEMPLATE.read_text(encoding="utf-8").split("\n")
    except OSError as error:
        print(f"error: cannot read the comment template {TEMPLATE}: {error}", file=sys.stderr)
        return 1

    try:
        comments = list_comments(args.issue, args.repo)
        comment = find_comment(args.issue, args.repo, comments)
        if comment is None:
            if args.mode != "ensure":
                print(
                    f"warning: no owned {MARKER} comment found; finish mode will not create one",
                    file=sys.stderr,
                )
                return 1
            if any(MARKER in (candidate.get("body") or "") for candidate in comments):
                print(
                    f"warning: an unowned {MARKER} comment exists; refusing to create a duplicate",
                    file=sys.stderr,
                )
                return 1
            if comments:
                print(
                    f"warning: issue already has comments but no owned {MARKER}; refusing to seed",
                    file=sys.stderr,
                )
                return 1
            comment = seed_comment(args.repo, args.issue, "\n".join(template))
        lines = (comment.get("body") or "").split("\n")
        upsert_row(
            lines, _row(args.run_url, args.model, args.run_summary, args.result, args.failure_reason)
        )
        if args.mode == "finish":
            set_open_pr(lines, args.pr_url.split())
        body = "\n".join(lines)
        if comment is not None and body == (comment.get("body") or ""):
            write_outputs(args.github_output, comment)
            return 0
        comment = send_comment(args.repo, args.issue, body, str(comment["id"]))
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    write_outputs(args.github_output, comment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
