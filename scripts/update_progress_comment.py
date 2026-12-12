#!/usr/bin/env python3
"""Keep the single agent progress comment on an issue up to date — stdlib only, no new dependencies."""

import argparse
import json
import os
import re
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


def _canonical_slug(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise ValueError(f"invalid repository slug: {value}")
    return value.lower()


def _identity_metadata(args: argparse.Namespace) -> str:
    fields = []
    if args.repository:
        fields.append(f"repository={_canonical_slug(args.repository)}")
    if args.issue_identity:
        if not args.issue_identity.isdigit():
            raise ValueError(f"invalid issue identity: {args.issue_identity}")
        fields.append(f"issue={args.issue_identity}")
    if args.branch:
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", args.branch) or ".." in args.branch:
            raise ValueError(f"invalid branch identity: {args.branch}")
        fields.append(f"branch={args.branch}")
    if args.commit:
        if not re.fullmatch(r"[0-9a-f]{7,40}", args.commit):
            raise ValueError(f"invalid commit identity: {args.commit}")
        fields.append(f"commit={args.commit}")
    if args.pushed_slugs:
        slugs = sorted({_canonical_slug(slug) for slug in args.pushed_slugs.split() if slug})
        fields.append(f"pushed-repositories={','.join(slugs)}")
    return "; ".join(fields)


def _is_data_row(line: str) -> bool:
    return line.startswith("| ") and not line.startswith("| Run") and not set(line) <= set("| -")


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
    matching = [index for index in range(start, end) if _cell(lines[index].removeprefix("| ").split(" | ")[0]) == run_url]
    if matching:
        lines[matching[0]] = row
        for index in reversed(matching[1:]):
            del lines[index]
        return
    lines.insert(end, row)


def recovery_context(body: str, current_run_url: str = "") -> dict:
    """Return the latest interrupted run metadata from the canonical progress body."""
    lines = body.splitlines()
    header = next((index for index, line in enumerate(lines) if line.startswith("| Run")), None)
    rows = []
    if header is not None:
        for line in lines[header + 2 :]:
            if not line.startswith("|"):
                break
            cells = [cell.strip() for cell in line.removeprefix("| ").removesuffix(" |").split(" | ")]
            if len(cells) == 5:
                rows.append(cells)
    interrupted = {"timeout", "cancellation", "signal-143", "runner-loss", "provider", "resource", "application", "unknown"}
    for run_url, _model, summary, _result, reason in reversed(rows):
        if current_run_url and run_url == current_run_url:
            continue
        match = re.search(r"classification=([a-z0-9-]+)", reason)
        if not match or match.group(1) not in interrupted:
            return {}
        original = re.search(r"original run=(https://[^;\s]+)", reason)
        identity = dict(re.findall(r"(?:^|; )([a-z-]+)=([^;]+)", reason))
        required = {"repository", "issue", "branch", "commit"}
        if not required <= identity.keys() or not original:
            return {}
        try:
            repository = _canonical_slug(identity["repository"])
            if not identity["issue"].isdigit():
                return {}
            branch = identity["branch"]
            if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or ".." in branch:
                return {}
            commit = identity["commit"]
            if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
                return {}
        except ValueError:
            return {}
        pushed = identity.get("pushed-repositories", repository).split(",")
        try:
            repositories = sorted({_canonical_slug(slug) for slug in pushed if slug})
        except ValueError:
            return {}
        start = next((i for i, line in enumerate(lines) if line == "### Open PR"), len(lines))
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")), len(lines))
        prs = re.findall(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+", "\n".join(lines[start:end]))
        return {
            "classification": match.group(1),
            "original_run_url": original.group(1) if original else run_url,
            "repository": repository,
            "issue": identity["issue"],
            "branch": branch,
            "commit": commit,
            "repositories": repositories,
            "pull_requests": list(dict.fromkeys(prs)),
        }
    return {}


def set_open_pr(lines: list[str], pr_urls: list[str]) -> None:
    """Replace the whole '### Open PR' section with one bare pull request URL per line."""
    if not pr_urls:
        return
    start = lines.index("### Open PR")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")),
        len(lines),
    )
    lines[start + 1 : end] = ["", *pr_urls, ""]


def authenticated_login() -> str:
    return run_gh("api", "user", "--jq", ".login").strip()


def find_comment(issue: str, repo: str) -> dict | None:
    """The newest marker comment of the authenticated user, or None.

    gh merges the paginated pages into one array; older versions print one array per
    page, so flatten that shape too. A foreign marker comment is never ours to edit.
    """
    login = authenticated_login()
    comments = json.loads(
        run_gh("api", "--paginate", f"repos/{repo}/issues/{issue}/comments?per_page=100")
    )
    if comments and isinstance(comments[0], list):
        comments = [comment for page in comments for comment in page]
    return max(
        (
            comment
            for comment in comments
            if (comment.get("user") or {}).get("login") == login
            and MARKER in (comment.get("body") or "")
        ),
        key=lambda comment: comment["created_at"],
        default=None,
    )


def send_comment(repo: str, issue: str, body: str, comment_id: str | None) -> dict:
    """Create (POST) or replace (PATCH) the comment body from a temp file.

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
        if comment_id:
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
        return json.loads(
            run_gh(
                "api", "-X", "POST", f"repos/{repo}/issues/{issue}/comments", "-F", f"body=@{path}"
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
    parser.add_argument("--classification", default="")
    parser.add_argument("--original-run-url", default="")
    parser.add_argument("--repository", default="")
    parser.add_argument("--issue-identity", default="")
    parser.add_argument("--branch", default="")
    parser.add_argument("--commit", default="")
    parser.add_argument("--pushed-slugs", default="")
    parser.add_argument("--pr-url", default="")
    parser.add_argument("--mode", choices=("ensure", "finish", "recovery"), required=True)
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
        comment = find_comment(args.issue, args.repo)
        if args.mode == "recovery":
            print(json.dumps(recovery_context((comment or {}).get("body", ""), args.run_url), sort_keys=True))
            return 0
        if comment is None:
            lines = template
            if args.mode == "finish":
                print(
                    "warning: no progress comment found; creating it from the template",
                    file=sys.stderr,
                )
        else:
            lines = (comment.get("body") or "").split("\n")
        failure_reason = args.failure_reason
        metadata = []
        if args.classification:
            metadata.append(f"classification={args.classification}")
        if args.original_run_url:
            metadata.append(f"original run={args.original_run_url}")
        identity = _identity_metadata(args)
        if identity:
            metadata.append(identity)
        if metadata:
            failure_reason = "; ".join(filter(None, [failure_reason, "; ".join(metadata)]))
        upsert_row(lines, _row(args.run_url, args.model, args.run_summary, args.result, failure_reason))
        if args.mode == "finish":
            set_open_pr(lines, args.pr_url.split())
        comment = send_comment(
            args.repo, args.issue, "\n".join(lines), str(comment["id"]) if comment else None
        )
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    write_outputs(args.github_output, comment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
