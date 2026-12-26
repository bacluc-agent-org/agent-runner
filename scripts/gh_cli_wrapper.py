#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import subprocess
import sys


STANDING_MARKER = "Never close this issue"
CLOSING_KEYWORD = r"(?:fix(?:es|ed)?|close(?:s|d)?|resolve(?:s|d)?)"
CLOSING_PREFIX = re.compile(
    rf"(?<!\w)(?:{CLOSING_KEYWORD}(?:\s*(?:,|and|:)\s*{CLOSING_KEYWORD})*)\s*:?\s*",
    re.IGNORECASE,
)
ISSUE_REF = re.compile(
    r"(?:https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/([0-9]+)"
    r"|(?<![A-Za-z0-9_./-])([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)#([0-9]+)"
    r"|(?<![A-Za-z0-9_./-])#([0-9]+))",
    re.IGNORECASE,
)
REF_SEPARATOR = re.compile(r"\s*(?:,|and)\s*", re.IGNORECASE)
PR_BODY_FLAGS = {
    "-b": "body", "--body": "body", "-F": "body_file", "--body-file": "body_file",
    "-R": "repo", "--repo": "repo",
}
API_BODY_FLAGS = {
    "-f": "raw_field", "--raw-field": "raw_field", "-F": "field", "--field": "field",
    "--input": "input",
}


def deny(reason):
    raise ValueError(reason)


def normalize_repo(repo):
    return re.sub(r"^(?:https?://)?github\.com/", "", repo, flags=re.IGNORECASE)


def owned_repo(repo):
    repo = normalize_repo(repo)
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        deny("use an explicit github.com OWNER/REPO")
    owner, name = repo.split("/")
    if owner.lower() not in {"bacluc", "bacluc-agent", "bacluc-agent-org"} or name in {".", ".."}:
        deny("create the PR in the bacluc-agent fork, not the upstream repository")


def parse_options(args, values, switches, strict=True):
    positional, parsed, pairs = [], {}, []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        if arg == "--" and not strict:
            positional.extend(args[index:])
            break
        key, separator, value = arg.partition("=")
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            key, separator, value = arg[:2], "=", arg[2:].removeprefix("=")
        if key in values:
            if not separator:
                if index == len(args):
                    if strict:
                        deny(f"missing value for {key}")
                    continue
                value = args[index]
                index += 1
            parsed.setdefault(values[key], []).append(value)
            pairs.append((key, values[key], value))
        elif strict and not (key in switches and (not separator or value in {"true", "false"})):
            deny(f"unsupported or ambiguous option {key}")
    return positional, parsed, pairs


def options(args, values, switches):
    positional, parsed, _ = parse_options(args, values, switches)
    return positional, parsed


def pr_subcommand(args):
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-R", "--repo"}:
            index += 2
        elif arg.startswith(("-R", "--repo=")):
            index += 1
        else:
            break
    return args[index] if index < len(args) else None


class StdinReader:
    def __init__(self):
        self.data = None

    def read(self):
        if self.data is None:
            self.data = sys.stdin.read()
        return self.data


def closing_refs(body):
    for prefix in CLOSING_PREFIX.finditer(body):
        pos = prefix.end()
        while True:
            match = ISSUE_REF.match(body, pos)
            if not match:
                break
            yield match
            separator = REF_SEPARATOR.match(body, match.end())
            if not separator:
                break
            pos = separator.end()


def warn_body_source(path, error):
    print(f"gh cli wrapper: warning: could not read body source {path}: {error}; allowing PR body because standing status is unknown", file=sys.stderr)


def read_file_source(value, reader, stdin_values, warn):
    if value in stdin_values:
        return reader.read()
    path = value.removeprefix("@")
    try:
        return Path(path).read_text()
    except (OSError, UnicodeError) as error:
        if warn:
            warn_body_source(path, error)
        return None


def body_file_body(value, reader):
    text = read_file_source(value, reader, {"-", "@-"}, True)
    if text is not None:
        return text
    if not value.startswith("@") and re.search(r"\s", value):
        return value
    return None


def field_body(value, reader):
    if not value.startswith("@"):
        return value
    text = read_file_source(value, reader, {"@-"}, True)
    return "" if text is None else text


def input_body(value, reader):
    if value in {"-", "@-"} or value.startswith("@"):
        text = read_file_source(value, reader, {"-", "@-"}, True)
    elif value.lstrip().startswith(("{", "[")):
        return value
    else:
        text = read_file_source(value, reader, set(), True)
    if text is not None:
        return text
    return None


def same_repo(left, right):
    return bool(left and right and normalize_repo(left).lower() == normalize_repo(right).lower())


def check_closing_refs(backend, body, default_repo, cache):
    if body is None:
        return
    if not isinstance(body, str):
        print("gh cli wrapper: warning: could not parse PR body; allowing because standing status is unknown", file=sys.stderr)
        return
    for match in closing_refs(body):
        if match.group(1):
            owner, repo, number = match.group(1), match.group(2), match.group(3)
        elif match.group(4):
            owner, repo, number = match.group(4), match.group(5), match.group(6)
        elif default_repo and "/" in default_repo:
            owner, repo = default_repo.split("/", 1)
            number = match.group(7)
        else:
            deny("PR body closing-links an issue with #N but no repository is known; use an explicit -R/--repo or the absolute issue URL")
        if (match.group(1) or match.group(4)) and not same_repo(f"{owner}/{repo}", default_repo):
            continue
        key = (owner.lower(), repo.lower(), number)
        if key not in cache:
            try:
                proc = subprocess.run(
                    [backend, "api", f"repos/{owner}/{repo}/issues/{number}", "--jq", ".body"],
                    capture_output=True, text=True, stdin=subprocess.DEVNULL,
                )
            except (OSError, UnicodeError, ValueError) as error:
                print(f"gh cli wrapper: warning: could not fetch {owner}/{repo}#{number} to check standing status; allowing PR body because issue standing status is unknown: {error}", file=sys.stderr)
                cache[key] = ""
                continue
            if proc.returncode:
                detail = (proc.stderr or proc.stdout or "issue fetch failed").strip().replace("\n", " ")
                print(f"gh cli wrapper: warning: could not fetch {owner}/{repo}#{number} to check standing status; allowing PR body because issue standing status is unknown: {detail}", file=sys.stderr)
                cache[key] = ""
            else:
                cache[key] = proc.stdout
        if STANDING_MARKER in cache[key]:
            deny(f'PR body closing-links standing issue https://github.com/{owner}/{repo}/issues/{number} ("{STANDING_MARKER}"); use a plain absolute URL without a closing keyword (Fixes/Closes/Resolves).')


def guard_pr_command(backend, args, reader):
    positional, _, pairs = parse_options(args, PR_BODY_FLAGS, {}, strict=False)
    repos = [value for key, _, value in pairs if key in {"-R", "--repo"}]
    repo = normalize_repo(repos[0]) if repos else None
    if not repo:
        for selector in positional:
            match = re.fullmatch(r"https?://github\.com/([^/]+/[^/]+)/pull/[0-9]+", selector, re.IGNORECASE)
            if match:
                repo = match.group(1)
                break
    cache = {}
    for key, _, value in pairs:
        if key in {"-b", "--body"}:
            check_closing_refs(backend, value, repo, cache)
        elif key in {"-F", "--body-file"}:
            check_closing_refs(backend, body_file_body(value, reader), repo, cache)


def guard_api_command(backend, args, owner, repo, reader):
    _, _, pairs = parse_options(args, API_BODY_FLAGS, {}, strict=False)
    cache = {}
    default_repo = f"{owner}/{repo}"
    for _, kind, value in pairs:
        if kind in {"raw_field", "field"}:
            name, separator, body = value.partition("=")
            if separator and name == "body":
                text = body if kind == "raw_field" else field_body(body, reader)
                check_closing_refs(backend, text, default_repo, cache)
        elif kind == "input":
            text = input_body(value, reader)
            if text is None:
                continue
            try:
                payload = json.loads(text)
            except (TypeError, ValueError) as error:
                print(f"gh cli wrapper: warning: could not parse PR request body; allowing because standing status is unknown: {error}", file=sys.stderr)
                continue
            if isinstance(payload, dict) and isinstance(payload.get("body"), str):
                check_closing_refs(backend, payload["body"], default_repo, cache)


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
        "body": ("-f", "--raw-field", "-F", "--field", "--input"),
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
    method = parsed.get("method", ["POST" if parsed.get("body") else "GET"])[0]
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
        return None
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
                return method, path
            if len(parts) < 3:
                deny("REST mutations require an owned repos/OWNER/REPO endpoint")
            owned_repo("/".join(parts[1:3]))
        else:
            deny("REST mutations require an owned repos/OWNER/REPO endpoint")
    return method, path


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
    reader = StdinReader()
    if args[0] == "pr":
        validate_pr(args[1:])
        if pr_subcommand(args[1:]) in {"create", "new", "edit"}:
            guard_pr_command(backend, args[1:], reader)
    elif args[0] == "api":
        api_target = validate_api(args[1:])
        if api_target:
            method, path = api_target
            parts = path.split("/")
            pr_create = (method == "POST" and len(parts) == 4
                         and parts[0].lower() == "repos" and parts[3].lower() == "pulls")
            pr_patch = (method == "PATCH" and len(parts) == 5
                        and parts[0].lower() == "repos" and parts[3].lower() == "pulls"
                        and parts[4].isdigit())
            if pr_create or pr_patch:
                guard_api_command(backend, args[1:], parts[1], parts[2], reader)
    if reader.data is not None:
        proc = subprocess.run([backend, *args], input=reader.data, text=True)
        sys.exit(proc.returncode)
    os.execv(backend, [backend, *args])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        print(f"gh cli wrapper: {error}", file=sys.stderr)
        sys.exit(1)
