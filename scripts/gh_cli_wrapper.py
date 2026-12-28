#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def deny(reason):
    raise ValueError(reason)


def owned_repo(repo):
    repo = re.sub(r"^(https://)?github\.com/", "", repo, flags=re.IGNORECASE)
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        deny("use an explicit github.com OWNER/REPO")
    owner, name = repo.split("/")
    if owner.lower() not in {"bacluc", "bacluc-agent", "bacluc-agent-org"} or name in {".", ".."}:
        deny("create the PR in the bacluc-agent fork, not the upstream repository")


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


_issue_cache = {}
_stdin_payload = None


def read_body_source(value, plain_file=False):
    global _stdin_payload
    if value == "-" or value == "@-":
        if _stdin_payload is None:
            _stdin_payload = sys.stdin.buffer.read()
        return _stdin_payload.decode("utf-8", errors="replace")
    if value.startswith("@"):
        return Path(value[1:]).read_text()
    if plain_file:
        return Path(value).read_text()
    return value


def issue_references(body, repo):
    repo = repo.lower()
    reference = r"(?:#[0-9]+|[A-Za-z0-9-]+/[A-Za-z0-9_.-]+#[0-9]+|https?://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/issues/[0-9]+)"
    found = []
    for match in re.finditer(
        rf"(?i)\b(?:fix(?:es|ed)?|close(?:s|d)?|resolve(?:s|d)?)(?:\s*:\s*|\s+)([^\n.!?]*)",
        body,
    ):
        for reference_match in re.finditer(reference, match.group(1)):
            value = reference_match.group(0)
            issue_repo, number = repo, None
            if value.startswith("#"):
                number = value[1:]
            elif value.startswith(("http://", "https://")):
                url_match = re.fullmatch(
                    r"https?://github\.com/([^/]+/[^/]+)/issues/([0-9]+)",
                    value,
                    flags=re.IGNORECASE,
                )
                if url_match:
                    issue_repo, number = url_match.groups()
            else:
                issue_repo, number = value.split("#")
            if issue_repo.lower() == repo:
                found.append((issue_repo, number, value))
    return found


def guard_body(backend, repo, body):
    for issue_repo, number, reference in issue_references(body, repo):
        key = (issue_repo.lower(), number)
        if key not in _issue_cache:
            result = subprocess.run(
                [backend, "api", f"repos/{issue_repo}/issues/{number}", "--jq", ".body"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
            )
            if result.returncode:
                print(f"gh cli wrapper: could not inspect {reference}; forwarding", file=sys.stderr)
                _issue_cache[key] = None
            else:
                _issue_cache[key] = result.stdout
        if _issue_cache[key] is not None and "Never close this issue" in _issue_cache[key]:
            deny(
                f"{reference} is a standing issue; use its absolute URL without a closing keyword"
            )


def guard_sources(backend, repo, sources):
    for value, plain_file in sources:
        try:
            guard_body(backend, repo, read_body_source(value, plain_file))
        except (OSError, UnicodeError) as error:
            print(f"gh cli wrapper: could not inspect body source {value}: {error}; forwarding",
                  file=sys.stderr)


def repo_from_pr_args(args):
    repos = []
    positional = []
    index = 0
    while index < len(args):
        value = args[index]
        if value in {"-R", "--repo"}:
            index += 1
            if index == len(args):
                deny("missing repository")
            repos.append(args[index])
        elif value.startswith(("-R", "--repo=")):
            repos.append(value[2:] if value.startswith("-R") else value.split("=", 1)[1])
        elif not value.startswith("-"):
            positional.append(value)
        index += 1
    url_repos = []
    for value in positional:
        match = re.fullmatch(r"https?://github\.com/([^/]+/[^/]+)/pull/[0-9]+", value,
                             flags=re.IGNORECASE)
        if match:
            url_repos.append(match.group(1))
    if len(repos) > 1 or len(url_repos) > 1 or (repos and url_repos and repos[0].lower() != url_repos[0].lower()):
        deny("PR mutation requires one unambiguous repository")
    return (repos or url_repos or [None])[0]


def current_repo(backend):
    result = subprocess.run(
        [backend, "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    repo = result.stdout.strip()
    if result.returncode or not repo:
        print("gh cli wrapper: could not resolve the current repository; forwarding", file=sys.stderr)
        return None
    return repo


def guard_pr_body_args(backend, args, repo):
    sources = []
    index = 0
    while index < len(args):
        arg = args[index]
        key, separator, value = arg.partition("=")
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            key, separator, value = arg[:2], "=", arg[2:].removeprefix("=")
        if key in {"-b", "--body"}:
            if not separator:
                index += 1
                if index >= len(args):
                    deny(f"missing value for {key}")
                value = args[index]
            sources.append((value, False))
        elif key in {"-F", "--body-file"}:
            if not separator:
                index += 1
                if index >= len(args):
                    deny(f"missing value for {key}")
                value = args[index]
            sources.append((value, True))
        index += 1
    if sources:
        guard_sources(backend, repo, sources)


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
    if args[0] in {"merge", "revert"}:
        validate_pr_mutation(prefix, args)
        return
    if args[0] == "edit":
        repo = repo_from_pr_args(prefix + args[1:])
        if repo is None and any(re.fullmatch(r"[0-9]+", value) for value in args[1:]):
            repo = current_repo(backend_path())
        if repo:
            owned_repo(repo)
            guard_pr_body_args(backend_path(), prefix + args[1:], repo)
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
    guard_pr_body_args(backend_path(), prefix + args[1:], parsed["repo"][0])


def validate_pr_mutation(prefix, args):
    values = {key: "repo" for key in ("-R", "--repo")}
    values.update({key: key for key in ("-b", "--body", "-F", "--body-file", "-t", "--title")})
    positional, parsed = options(
        prefix + args[1:],
        values,
        {"-d", "--admin", "--auto", "--delete-branch", "--help"},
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


def validate_api(args):
    values = {key: key for key in ("--cache", "-q", "--jq", "-p", "--preview", "-t", "--template")}
    for name, flags in {
        "method": ("-X", "--method"), "host": ("--hostname",),
        "body": ("-f", "--raw-field", "-F", "--field"),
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
    method = parsed.get("method", ["POST" if parsed.get("body") or parsed.get("input") else "GET"])[0]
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
        pr_body_endpoint = (
            len(parts) in {4, 5}
            and parts[0].lower() == "repos"
            and parts[3].lower() == "pulls"
            and (len(parts) == 4 or parts[4].isdigit())
            and method in {"POST", "PATCH"}
        )
        if pr_body_endpoint:
            guard_api_body(backend_path(), "/".join(parts[1:3]), parsed)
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


def backend_path():
    return Path(__file__).resolve().with_name("real-gh").read_text().strip()


def guard_api_body(backend, repo, parsed):
    sources = []
    for field in parsed.get("body", []):
        key, separator, value = field.partition("=")
        if key == "body" and separator:
            sources.append((value, False))
    for value in parsed.get("input", []):
        try:
            payload = json.loads(read_body_source(value, True))
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as error:
            print(f"gh cli wrapper: could not inspect API body source {value}: {error}; forwarding",
                  file=sys.stderr)
            continue
        if isinstance(payload, dict) and isinstance(payload.get("body"), str):
            guard_body(backend, repo, payload["body"])
    guard_sources(backend, repo, sources)


def validate_graphql(parsed):
    fields = parsed.get("body", [])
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
    elif args[0] == "api":
        validate_api(args[1:])
    if _stdin_payload is not None:
        stdin_file = tempfile.TemporaryFile()
        stdin_file.write(_stdin_payload)
        stdin_file.seek(0)
        os.dup2(stdin_file.fileno(), sys.stdin.fileno())
    os.execv(backend, [backend, *args])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        print(f"gh cli wrapper: {error}", file=sys.stderr)
        sys.exit(1)
