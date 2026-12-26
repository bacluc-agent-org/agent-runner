#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def deny(reason):
    raise ValueError(reason)


def owned_repo(repo):
    repo = re.sub(r"^(https://)?github\.com/", "", repo, flags=re.IGNORECASE)
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        deny("use an explicit github.com OWNER/REPO")
    owner, name = repo.split("/")
    if owner.lower() not in {"bacluc", "bacluc-agent", "bacluc-agent-org"} or name in {".", ".."}:
        deny("create the PR in the bacluc-agent fork, not the upstream repository")


MARKER = "<!-- agent-progress -->"
REPORT_HEADING = "### Management summary"


def is_progress_report(text):
    non_empty = 0
    for line in text.splitlines():
        stripped = line.strip().lstrip("\ufeff")
        if not stripped:
            continue
        non_empty += 1
        if stripped == MARKER or stripped.startswith("<!-- agent-progress:"):
            return True
        if non_empty <= 10 and stripped.startswith(REPORT_HEADING):
            return True
    return False


_STDIN = None


def stdin_bytes():
    global _STDIN
    if _STDIN is None:
        _STDIN = sys.stdin.buffer.read()
    return _STDIN


def read_body_source(path):
    try:
        if path == "-":
            return stdin_bytes().decode("utf-8")
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        deny(f"cannot read issue body from {path or '<empty path>'}")


def deny_progress_body():
    deny(
        "issue bodies must not be overwritten with an agent progress report; "
        "update the progress comment instead with "
        "`gh api -X PATCH repos/<owner>/<repo>/issues/comments/<id> -F body=@<file>` "
        "and edit an issue body only when the task asks for it"
    )


def is_issue_body_route(method, parts):
    if len(parts) < 4 or parts[0].lower() != "repos" or parts[3].lower() != "issues":
        return False
    if method in {"POST", "PATCH", "PUT"} and len(parts) == 4:
        return True
    if method in {"PATCH", "PUT"} and len(parts) == 5 and (
        parts[4].isdigit() or parts[4] == "{number}"
    ):
        return True
    return False


def validate_issue_body(parsed):
    for text in parsed.get("body", []):
        if is_progress_report(text):
            deny_progress_body()
    for path in parsed.get("body-file", []):
        if not path:
            deny("cannot read issue body from an empty path")
        if is_progress_report(read_body_source(path)):
            deny_progress_body()


def validate_api_issue_body(parsed):
    for entry in parsed.get("raw-field", []) + parsed.get("field", []):
        key, _, value = entry.partition("=")
        if key != "body":
            continue
        if value.startswith("@"):
            path = value[1:]
            if not path:
                deny("cannot read issue body from an empty path")
            text = read_body_source(path)
        else:
            text = value
        if is_progress_report(text):
            deny_progress_body()
    for path in parsed.get("input", []):
        try:
            payload = json.loads(read_body_source(path))
        except json.JSONDecodeError:
            deny("issue body payload must be valid JSON")
        if not isinstance(payload, dict):
            deny("issue body payload must be a JSON object")
        body = payload.get("body")
        if body is None:
            continue
        if not isinstance(body, str):
            deny("issue body must be a JSON string")
        if is_progress_report(body):
            deny_progress_body()


def options(args, values, switches):
    positional, parsed = [], {}
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        key, separator, value = arg.partition("=")
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            key, separator, value = arg[:2], "=", arg[2:].removeprefix("=")
        if key in values:
            if not separator:
                if index == len(args):
                    deny(f"missing value for {key}")
                value = args[index]
                index += 1
            parsed.setdefault(values[key], []).append(value)
        elif key in switches and (not separator or value in {"true", "false"}):
            continue
        else:
            deny(f"unsupported or ambiguous option {key}")
    return positional, parsed


def split_repo_prefix(args):
    prefix = []
    while args and (args[0] in {"-R", "--repo"} or args[0].startswith(("-R", "--repo="))):
        flag, *args = args
        prefix.append(flag)
        if flag in {"-R", "--repo"}:
            if not args:
                deny("missing repository")
            value, *args = args
            prefix.append(value)
    return prefix, args


def validate_pr(args):
    prefix = []
    while args and (args[0] in {"-R", "--repo"} or args[0].startswith(("-R", "--repo="))):
        flag, *args = args
        prefix.append(flag)
        if flag in {"-R", "--repo"}:
            if not args:
                deny("missing repository")
            value, *args = args
            prefix.append(value)
    if not args or args[0].startswith("-"):
        deny("use gh pr SUBCOMMAND followed by options")
    if args[0] == "merge":
        validate_pr_mutation(prefix, args)
    if args[0] == "revert":
        validate_revert(prefix, args)
        return
    if args[0] not in {"create", "new"}:
        return
    values = {key: "repo" for key in ("-R", "--repo")}
    values.update({key: key for key in (
        "-a", "--assignee", "--attach", "-B", "--base", "-b", "--body", "-F", "--body-file",
        "-H", "--head", "-l", "--label", "-m", "--milestone", "-p", "--project", "--recover",
        "-r", "--reviewer", "-T", "--template", "-t", "--title",
    )})
    positional, parsed = options(prefix + args[1:], values, {
        "-d", "--draft", "--dry-run", "-e", "--editor", "-f", "--fill", "--fill-first",
        "--fill-verbose", "--no-maintainer-edit", "-w", "--web", "--help",
    })
    if positional or len(parsed.get("repo", [])) != 1:
        deny("PR creation requires exactly one explicit -R/--repo destination")
    owned_repo(parsed["repo"][0])


def validate_revert(prefix, args):
    values = {key: "repo" for key in ("-R", "--repo")}
    values.update({key: key for key in ("-b", "--body", "-F", "--body-file", "-t", "--title")})
    positional, parsed = options(prefix + args[1:], values, {"-d", "--draft", "--help"})
    if len(positional) != 1:
        deny("PR revert requires exactly one PR number or github.com PR URL")
    repos = parsed.get("repo", [])
    if len(repos) > 1:
        deny("PR revert requires exactly one explicit -R/--repo destination")
    selector = positional[0]
    match = re.fullmatch(r"https?://github\.com/([^/]+/[^/]+)/pull/[0-9]+", selector, flags=re.IGNORECASE)
    url_repo = match.group(1) if match else None
    if repos:
        owned_repo(repos[0])
    if url_repo:
        owned_repo(url_repo)
    if not repos and not url_repo:
        deny("PR revert requires an explicit -R/--repo destination or a github.com PR URL")


def validate_pr_mutation(prefix, args):
    values = {key: "repo" for key in ("-R", "--repo")}
    values.update({key: key for key in ("-b", "--body", "-F", "--body-file", "-t", "--title")})
    positional, parsed = options(
        prefix + args[1:], values, {"-d", "--admin", "--auto", "--delete-branch", "--help"}
    )
    if len(positional) != 1:
        deny(f"PR {args[0]} requires exactly one PR number or github.com PR URL")
    repos = parsed.get("repo", [])
    if len(repos) > 1:
        deny(f"PR {args[0]} requires exactly one explicit -R/--repo destination")
    selector = positional[0]
    match = re.fullmatch(r"https?://github\.com/([^/]+/[^/]+)/pull/[0-9]+", selector, flags=re.IGNORECASE)
    url_repo = match.group(1) if match else None
    if repos:
        owned_repo(repos[0])
    if url_repo:
        owned_repo(url_repo)
    if not repos and not url_repo:
        deny(f"PR {args[0]} requires an explicit -R/--repo destination or a github.com PR URL")


ISSUE_VALUES = {
    "-R": "repo", "--repo": "repo",
    "-b": "body", "--body": "body", "-F": "body-file", "--body-file": "body-file",
    "-t": "title", "--title": "title",
    "-a": "assignee", "--assignee": "assignee",
    "--add-assignee": "add-assignee", "--remove-assignee": "remove-assignee",
    "-l": "label", "--label": "label", "--add-label": "add-label",
    "--remove-label": "remove-label",
    "-m": "milestone", "--milestone": "milestone",
    "-p": "project", "--project": "project", "--add-project": "add-project",
    "--remove-project": "remove-project",
    "--attach": "attach", "-T": "template", "--template": "template",
    "--type": "type", "--parent": "parent",
    "--add-sub-issue": "add-sub-issue", "--remove-sub-issue": "remove-sub-issue",
    "--add-blocked-by": "add-blocked-by", "--remove-blocked-by": "remove-blocked-by",
    "--add-blocking": "add-blocking", "--remove-blocking": "remove-blocking",
}
ISSUE_SWITCHES = {
    "-e", "--editor", "-w", "--web", "--help", "--recover",
    "--remove-milestone", "--remove-parent", "--remove-type",
}


def validate_issue(args):
    prefix, args = split_repo_prefix(args)
    if not args or args[0] not in {"edit", "create", "new"}:
        return
    _, parsed = options(prefix + args[1:], ISSUE_VALUES, ISSUE_SWITCHES)
    validate_issue_body(parsed)


def validate_api(args):
    values = {key: key for key in ("--cache", "-q", "--jq", "-p", "--preview", "-t", "--template")}
    for name, flags in {
        "method": ("-X", "--method"), "host": ("--hostname",),
        "raw-field": ("-f", "--raw-field"), "field": ("-F", "--field"),
        "input": ("--input",),
        "header": ("-H", "--header"),
    }.items():
        values.update(dict.fromkeys(flags, name))
    positional, parsed = options(args, values, {
        "-i", "--include", "--paginate", "--silent", "--slurp", "--verbose",
        "--help", "--allow-escape-sequences",
    })
    if len(positional) != 1 or len(parsed.get("method", [])) > 1 or len(parsed.get("host", [])) > 1:
        deny("API calls require one unambiguous endpoint, method and host")
    if parsed.get("host", ["github.com"])[0].lower() != "github.com":
        deny("only github.com is supported")
    for header in parsed.get("header", []):
        if header.partition(":")[0].lower() not in {
            "accept", "authorization", "content-type", "x-github-api-version", "user-agent",
        }:
            deny("unsupported API header; routing overrides are not allowed")
    method = parsed.get(
        "method",
        ["POST" if any(parsed.get(key) for key in ("raw-field", "field", "input")) else "GET"],
    )[0]
    if method not in {"GET", "HEAD", "OPTIONS", "POST", "PATCH", "PUT", "DELETE"}:
        deny("unsupported HTTP method")
    endpoint = positional[0]
    if endpoint.startswith("https://api.github.com/"):
        endpoint = endpoint.removeprefix("https://api.github.com/")
    else:
        endpoint = endpoint.removeprefix("/")
    path, query, _ = endpoint.partition("?")
    path = path.rstrip("/")
    if path.lower() == "graphql":
        validate_graphql(parsed)
        return
    if not re.fullmatch(r"[A-Za-z0-9_{}.-]+(?:/[A-Za-z0-9_{}.-]+)*", path) or any(
        part in {".", ".."} for part in path.split("/")
    ):
        deny("use a canonical github.com REST path without encoding or routing overrides")
    if method not in {"GET", "HEAD", "OPTIONS"}:
        if query:
            deny("put mutation parameters in fields, not the endpoint URL")
        parts = path.split("/")
        if parts[-1].lower() == "pulls":
            if len(parts) != 4 or parts[0] != "repos" or parts[3] != "pulls":
                deny("PR creation requires the canonical repos/OWNER/REPO/pulls endpoint")
            owned_repo("/".join(parts[1:3]))
        elif parts[-1].lower() == "reverts":
            if len(parts) != 6 or parts[0] != "repos" or parts[3].lower() != "pulls":
                deny("PR revert requires the canonical repos/OWNER/REPO/pulls/N/reverts endpoint")
            owned_repo("/".join(parts[1:3]))
        elif parts[0].lower() == "repos":
            if parts[-1].lower() == "forks" or (
                len(parts) >= 6
                and parts[3].lower() == "actions"
                and parts[-1].lower() == "dispatches"
            ):
                return
            if len(parts) < 3:
                deny("REST mutations require an owned repos/OWNER/REPO endpoint")
            owned_repo("/".join(parts[1:3]))
        else:
            deny("REST mutations require an owned repos/OWNER/REPO endpoint")
        if is_issue_body_route(method, parts):
            validate_api_issue_body(parsed)


def validate_graphql(parsed):
    fields = parsed.get("raw-field", []) + parsed.get("field", []) + parsed.get("input", [])
    queries = [field.partition("=")[2] for field in fields if field.startswith("query=")]
    if len(queries) != 1 or any(
        not field.partition("=")[0] in {
            "query", "owner", "login", "number", "projectId", "itemId", "fieldId",
            "afterId", "singleSelectOptionId",
        }
        for field in fields
    ):
        deny("GraphQL requires a project-v2 query")
    tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", queries[0]))
    allowed = {
        "ProjectV2", "ProjectV2FieldConfiguration", "ProjectV2Item",
        "ProjectV2SingleSelectField", "organization", "projectV2", "projectV2Items",
        "updateProjectV2ItemFieldValue", "updateProjectV2ItemPosition", "query", "mutation",
        "node", "id", "number", "after", "afterId", "first", "last", "field", "fields", "input",
        "items", "nodes", "pageInfo", "hasNextPage", "endCursor", "position", "fieldId",
        "singleSelectOptionId", "projectId", "itemId", "organizationId", "owner", "login",
        "cursor", "value", "clientMutationId", "projectV2Item", "null", "true", "false",
        "Int", "String", "ID",
    }
    if not tokens or not tokens <= allowed:
        deny("only project-v2 GraphQL operations are supported")


def main():
    backend = Path(__file__).resolve().with_name("real-gh").read_text().strip()
    if not os.path.isabs(backend) or not os.access(backend, os.X_OK) or Path(backend).resolve() == Path(__file__).resolve():
        deny("real gh backend is missing or recursive; reinstall the guard")
    args = sys.argv[1:]
    if not args or args[0] not in {
        "api", "auth", "browse", "cache", "codespace", "completion", "config", "gist", "gpg-key",
        "help", "issue", "label", "org", "pr", "project", "release", "repo", "ruleset", "run",
        "search", "secret", "ssh-key", "status", "variable", "workflow", "version", "--version", "--help",
    }:
        deny("only builtin commands are supported; aliases and extensions are disabled")
    aliases = subprocess.run([backend, "alias", "list"], capture_output=True, text=True)
    if aliases.returncode:
        deny("cannot check configured gh aliases")
    if any(line.split(":", 1)[0].strip() == args[0] for line in aliases.stdout.splitlines()):
        deny("configured alias execution is disabled; use the builtin command explicitly")
    if os.environ.get("GH_HOST", "github.com").lower() != "github.com":
        deny("only github.com is supported")
    if args[0] == "pr":
        validate_pr(args[1:])
    elif args[0] == "issue":
        validate_issue(args[1:])
    elif args[0] == "api":
        validate_api(args[1:])
    if _STDIN is not None:
        sys.exit(subprocess.run([backend, *args], input=_STDIN).returncode)
    os.execv(backend, [backend, *args])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        print(f"gh cli wrapper: {error}", file=sys.stderr)
        sys.exit(1)
