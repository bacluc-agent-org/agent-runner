#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

CACHE_ISSUE_TITLE = "gh-cli cache"
DEFAULT_TTL_SECONDS = 86400
CACHE_ISSUE_BODY_LIMIT = 65536
CACHE_ISSUE_TIMEOUT = 30

READ_ONLY_SUBCOMMANDS = {
    "issue": {"view", "list"},
    "pr": {"view", "list"},
    "run": {"view", "list"},
    "repo": {"view", "list"},
}


def _stderr(message):
    print(f"gh cli cache: {message}", file=sys.stderr)


def _now_utc():
    return datetime.now(timezone.utc)


def _parse_rfc3339(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _format_rfc3339(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ttl_seconds():
    raw = os.environ.get("GH_CACHE_TTL_SECONDS")
    if raw is None or raw == "":
        return DEFAULT_TTL_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_TTL_SECONDS
    if value < 0:
        return DEFAULT_TTL_SECONDS
    return value


def _cache_path():
    runner_temp = os.environ.get("RUNNER_TEMP")
    if not runner_temp:
        return None
    return Path(runner_temp) / "gh-cli-cache" / "snapshot.json"


def _journal_path():
    runner_temp = os.environ.get("RUNNER_TEMP")
    if not runner_temp:
        return None
    return Path(runner_temp) / "gh-cli-cache" / "mutations.jsonl"


def _load_local_cache():
    path = _cache_path()
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _save_local_cache(cache):
    path = _cache_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _record_mutation(mutation, cache):
    path = _journal_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "mutation": mutation,
            "baseline": _cache_fingerprint(cache),
            "recorded_at": _format_rfc3339(_now_utc()),
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
    except Exception:
        _stderr("mutation journal update failed")


def _cache_fingerprint(cache):
    import hashlib
    payload = json.dumps(cache if isinstance(cache, dict) else {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalise_repo(repo):
    if not repo:
        return ""
    return repo.strip().lower()


def _extract_repo(argv):
    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        if arg == "-R" or arg == "--repo":
            if index < len(argv):
                return argv[index]
            return None
        if arg.startswith("-R") and arg != "-R":
            value = arg[2:]
            return value[1:] if value.startswith("=") else value
        if arg.startswith("--repo="):
            return arg[len("--repo="):]
    return None


def _canonical_endpoint(value):
    if not isinstance(value, str):
        return value
    endpoint = value
    if endpoint.startswith("https://api.github.com/"):
        endpoint = endpoint[len("https://api.github.com/"):]
    else:
        endpoint = endpoint.lstrip("/")
    endpoint = endpoint.rstrip("/")
    path, sep, query = endpoint.partition("?")
    if not sep:
        return path
    try:
        from urllib.parse import parse_qsl, urlencode
        pairs = parse_qsl(query, keep_blank_values=True)
        pairs.sort()
        query = urlencode(pairs)
    except Exception:
        pass
    return f"{path}?{query}" if query else path


def _normalise_argv(argv):
    normalised = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        # --repo / -R
        if arg == "--repo" or arg == "-R":
            if index < len(argv):
                normalised.extend(["--repo", _normalise_repo(argv[index])])
                index += 1
            else:
                normalised.append("--repo")
            continue
        if arg.startswith("--repo="):
            normalised.extend(["--repo", _normalise_repo(arg[len("--repo="):])])
            continue
        if arg.startswith("-R") and arg != "-R":
            value = arg[2:]
            if value.startswith("="):
                value = value[1:]
            normalised.extend(["--repo", _normalise_repo(value)])
            continue
        # --method / -X
        if arg == "--method" or arg == "-X":
            if index < len(argv):
                normalised.extend(["--method", argv[index].upper()])
                index += 1
            else:
                normalised.append("--method")
            continue
        if arg.startswith("--method="):
            normalised.extend(["--method", arg[len("--method="):].upper()])
            continue
        if arg.startswith("-X") and arg != "-X":
            value = arg[2:]
            if value.startswith("="):
                value = value[1:]
            normalised.extend(["--method", value.upper()])
            continue
        # --jq / -q
        if arg == "--jq" or arg == "-q":
            if index < len(argv):
                normalised.extend(["--jq", argv[index]])
                index += 1
            else:
                normalised.append("--jq")
            continue
        if arg.startswith("--jq="):
            normalised.extend(["--jq", arg[len("--jq="):]])
            continue
        if arg.startswith("-q") and arg != "-q":
            value = arg[2:]
            if value.startswith("="):
                value = value[1:]
            normalised.extend(["--jq", value])
            continue
        normalised.append(arg)
    # canonicalize api endpoint positionally (first non-option after 'api')
    if normalised and normalised[0] == "api":
        i = 1
        while i < len(normalised):
            token = normalised[i]
            if token == "--":
                if i + 1 < len(normalised):
                    normalised[i + 1] = _canonical_endpoint(normalised[i + 1])
                break
            if token.startswith("-"):
                # skip value for known option-taking flags
                if token in {"--method", "--hostname", "--cache", "--jq", "-p", "--preview", "-t", "--template",
                             "-f", "--raw-field", "-F", "--field", "--input", "-H", "--header"}:
                    i += 2
                    continue
                i += 1
                continue
            normalised[i] = _canonical_endpoint(token)
            break
    return normalised


def _cache_key(argv, repo):
    return json.dumps(
        {"repo": _normalise_repo(repo), "argv": _normalise_argv(argv)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _backend_run(backend, args, *, capture=True, input_bytes=None, timeout=None):
    stdin = subprocess.DEVNULL if capture and input_bytes is None else None
    try:
        result = subprocess.run(
            [backend, *args],
            input=input_bytes,
            stdin=stdin,
            capture_output=capture,
            timeout=timeout,
        )
        return result
    except OSError:
        raise
    except subprocess.TimeoutExpired as error:
        return subprocess.CompletedProcess([backend, *args], 1, error.stdout or b"", error.stderr or b"")


def _issue_repo(argv):
    repo = _extract_repo(argv)
    if repo:
        return _normalise_repo(repo)
    return _normalise_repo(os.environ.get("ISSUE_REPOSITORY", ""))


def _memo_path():
    runner_temp = os.environ.get("RUNNER_TEMP")
    if not runner_temp:
        return None
    return Path(runner_temp) / "gh-cache-issue.json"


def _load_issue_memo():
    path = _memo_path()
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _save_issue_memo(data):
    path = _memo_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _normalise_issue_number(value):
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None


def _resolve_cache_issue(backend, repo):
    env_issue = os.environ.get("GH_CACHE_ISSUE", "").strip()
    if env_issue:
        return env_issue
    repo = _normalise_repo(repo)
    if not repo:
        return None
    memo = _load_issue_memo()
    if isinstance(memo, dict) and _normalise_repo(memo.get("repo")) == repo:
        number = _normalise_issue_number(memo.get("issue"))
        if number:
            return number
    try:
        result = _backend_run(
            backend,
            ["issue", "list", "-R", repo, "--search", f"{CACHE_ISSUE_TITLE} in:title", "--json", "number,title"],
            timeout=CACHE_ISSUE_TIMEOUT,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    try:
        items = json.loads(result.stdout.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("title") != CACHE_ISSUE_TITLE:
            continue
        number = _normalise_issue_number(item.get("number"))
        if number:
            _save_issue_memo({"repo": repo, "issue": number})
            return number
    return None


def _read_issue_cache(backend, repo, issue):
    args = ["issue", "view", str(issue)]
    if repo:
        args.extend(["-R", repo])
    args.extend(["--json", "body", "--jq", ".body"])
    try:
        result = _backend_run(backend, args, timeout=CACHE_ISSUE_TIMEOUT)
    except Exception:
        return {}
    if result.returncode != 0:
        return {}
    body = result.stdout.decode("utf-8", errors="replace")
    if not body.strip():
        return {}
    try:
        data = json.loads(body)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_issue_cache(backend, repo, issue, cache):
    body = json.dumps(cache, separators=(",", ":"), ensure_ascii=False)
    if len(body.encode("utf-8")) > CACHE_ISSUE_BODY_LIMIT:
        cache = _prune_to_limit(cache)
        body = json.dumps(cache, separators=(",", ":"), ensure_ascii=False)
    if len(body.encode("utf-8")) > CACHE_ISSUE_BODY_LIMIT:
        _stderr("cache issue body exceeds limit after pruning; skipping issue write")
        return False
    tmp_dir = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    fd, tmp_path = tempfile.mkstemp(prefix="gh-cache-", suffix=".json", dir=tmp_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        args = ["issue", "edit", str(issue)]
        if repo:
            args.extend(["-R", repo])
        args.extend(["--body-file", tmp_path])
        try:
            result = _backend_run(backend, args, timeout=CACHE_ISSUE_TIMEOUT)
        except Exception:
            return False
        return result.returncode == 0
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _entry_fresh(entry, now):
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("stdout"), str):
        return False
    if not isinstance(entry.get("returncode"), int):
        return False
    ttl = entry.get("ttl_seconds")
    if not isinstance(ttl, int) or ttl < 0:
        return False
    cached_at = _parse_rfc3339(entry.get("cached_at"))
    if cached_at is None:
        return False
    age = (now - cached_at).total_seconds()
    return age < ttl


def _is_stale_entry(entry):
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("stdout"), str):
        return False
    if not isinstance(entry.get("returncode"), int):
        return False
    cached_at = _parse_rfc3339(entry.get("cached_at"))
    ttl = entry.get("ttl_seconds")
    return cached_at is not None and isinstance(ttl, int) and ttl >= 0


def _prune_expired(cache, now):
    if not isinstance(cache, dict):
        return {}
    kept = {}
    for key, entry in cache.items():
        if not isinstance(entry, dict):
            continue
        if _entry_fresh(entry, now):
            kept[key] = entry
    return kept


def _body_size(data):
    return len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _prune_to_limit(cache, *, keep_key=None):
    now = _now_utc()
    if not isinstance(cache, dict):
        return {}
    valid = {}
    for key, entry in cache.items():
        if isinstance(key, str) and isinstance(entry, dict) and _is_stale_entry(entry):
            valid[key] = entry
    if keep_key is not None and keep_key not in valid and isinstance(cache.get(keep_key), dict):
        # keep the just-written entry even if caller passed an odd entry
        valid[keep_key] = cache[keep_key]
    if _body_size(valid) <= CACHE_ISSUE_BODY_LIMIT:
        return valid
    fresh = {k: v for k, v in valid.items() if _entry_fresh(v, now)}
    expired = {k: v for k, v in valid.items() if not _entry_fresh(v, now)}

    def _sorted_items(data):
        items = []
        for key, entry in data.items():
            cached_at = _parse_rfc3339(entry.get("cached_at")) or datetime.min.replace(tzinfo=timezone.utc)
            items.append((cached_at, key, entry))
        items.sort(key=lambda item: (item[0], item[1]))
        return items

    expired_items = _sorted_items(expired)
    fresh_items = _sorted_items(fresh)
    result = dict(valid)
    for items in (expired_items, fresh_items):
        for _, key, _ in items:
            if key == keep_key:
                continue
            if _body_size(result) <= CACHE_ISSUE_BODY_LIMIT:
                return result
            result.pop(key, None)
    return result


def _merge_caches(base, overlay, now):
    merged = {}
    for source in (base, overlay):
        if not isinstance(source, dict):
            continue
        for key, entry in source.items():
            if isinstance(key, str) and isinstance(entry, dict):
                merged[key] = entry
    return _prune_to_limit(merged)


def _load_effective_cache(backend, repo, issue):
    local = _load_local_cache()
    if isinstance(local, dict):
        return local
    remote = _read_issue_cache(backend, repo, issue)
    _save_local_cache(remote)
    return remote


def _split_options(argv, values, switches):
    # lightweight option parser: returns (positional, parsed) similar to wrapper
    positional, parsed = [], {}
    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        key, separator, value = arg.partition("=")
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            key, separator, value = arg[:2], "=", arg[2:].removeprefix("=")
        if key in values:
            if not separator:
                if index == len(argv):
                    return positional, parsed
                value = argv[index]
                index += 1
            parsed.setdefault(values[key], []).append(value)
        elif key in switches and (not separator or value in {"true", "false"}):
            continue
        else:
            # unknown option: keep parsing but don't fail; caller decides
            parsed.setdefault("__unknown__", []).append(key)
    return positional, parsed


def _api_method(argv):
    # argv is args after 'api'
    values = {key: key for key in ("--cache", "-q", "--jq", "-p", "--preview", "-t", "--template")}
    for name, flags in {
        "method": ("-X", "--method"),
        "host": ("--hostname",),
        "body": ("-f", "--raw-field", "-F", "--field", "--input"),
        "header": ("-H", "--header"),
    }.items():
        values.update(dict.fromkeys(flags, name))
    positional, parsed = _split_options(argv, values, {
        "-i", "--include", "--paginate", "--silent", "--slurp", "--verbose",
        "--help", "--allow-escape-sequences",
    })
    if parsed.get("__unknown__"):
        return None, positional, parsed
    if len(positional) != 1 or len(parsed.get("method", [])) > 1 or len(parsed.get("host", [])) > 1:
        return None, positional, parsed
    method = parsed.get("method", ["POST" if parsed.get("body") else "GET"])[0].upper()
    return method, positional, parsed


def _api_endpoint_info(argv):
    method, positional, parsed = _api_method(argv)
    if method is None or not positional:
        return None
    endpoint = positional[0]
    if endpoint.startswith("https://api.github.com/"):
        endpoint = endpoint.removeprefix("https://api.github.com/")
    else:
        endpoint = endpoint.removeprefix("/")
    path, query, _ = endpoint.partition("?")
    path = path.rstrip("/")
    return {
        "method": method,
        "endpoint": endpoint,
        "path": path,
        "query": query,
        "parsed": parsed,
        "positional": positional,
    }


def _is_graphql_api(argv):
    info = _api_endpoint_info(argv)
    return bool(info and info["path"].lower() == "graphql")


def _has_graphql_marker(argv):
    for token in argv:
        if not isinstance(token, str):
            continue
        lowered = token.lower()
        if lowered == "graphql" or lowered == "/graphql" or lowered.startswith("graphql?") or lowered.startswith("/graphql?"):
            return True
        if "api.github.com/graphql" in lowered:
            return True
    return False


def _is_cacheable_read(argv):
    if not argv:
        return False
    cmd = argv[0]
    if cmd == "api":
        info = _api_endpoint_info(argv[1:])
        if not info:
            return False
        if info["path"].lower() == "graphql" or _has_graphql_marker(argv[1:]):
            return False
        if info["parsed"].get("body"):
            return False
        if info["method"] not in {"GET", "HEAD"}:
            return False
        return True
    if cmd == "search":
        return len(argv) >= 2 and not argv[1].startswith("-")
    if cmd in READ_ONLY_SUBCOMMANDS:
        if len(argv) < 2:
            return False
        sub = argv[1]
        if sub.startswith("-"):
            return False
        return sub in READ_ONLY_SUBCOMMANDS[cmd]
    return False


def _body_from_inline_flag(value):
    # value may be key=value or just value (for -f/-F style)
    return value


def _read_body_file(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except Exception:
        return None


def _needs_stdin(argv):
    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        if arg in {"--body-file", "--input"}:
            if index >= len(argv):
                return True
            if argv[index] == "-":
                return True
            index += 1
            continue
        if arg.startswith("--body-file=") or arg.startswith("--input="):
            if arg.split("=", 1)[1] == "-":
                return True
            continue
        if arg in {"-f", "--raw-field", "-F", "--field", "-b", "--body"}:
            if index >= len(argv):
                return True
            value = argv[index]
            index += 1
        elif arg.startswith("--raw-field=") or arg.startswith("--field=") or arg.startswith("--body="):
            value = arg.split("=", 1)[1]
        elif arg.startswith("-f") and arg != "-f":
            value = arg[2:]
        elif arg.startswith("-F") and arg != "-F":
            value = arg[2:]
        elif arg.startswith("-b") and arg != "-b":
            value = arg[2:]
        else:
            continue
        if value == "-":
            return True
        if "=" in value:
            _, field_value = value.split("=", 1)
            if field_value == "@-":
                return True
        elif value.startswith("@-"):
            return True
    return False


def _extract_body(argv):
    # returns (body_or_none, unknown). unknown True when body comes from stdin/cannot be extracted.
    index = 0
    while index < len(argv):
        arg = argv[index]
        index += 1
        key = None
        value = None
        if arg in {"-f", "--raw-field", "-F", "--field", "-b", "--body"}:
            if index >= len(argv):
                return None, True
            key = arg
            value = argv[index]
            index += 1
        elif arg.startswith("--raw-field=") or arg.startswith("--field=") or arg.startswith("--body="):
            key, value = arg.split("=", 1)
        elif arg.startswith("-f") and arg != "-f":
            key, value = "-f", arg[2:]
        elif arg.startswith("-F") and arg != "-F":
            key, value = "-F", arg[2:]
        elif arg.startswith("-b") and arg != "-b":
            key, value = "-b", arg[2:]
        elif arg == "--body-file":
            if index >= len(argv):
                return None, True
            path = argv[index]
            index += 1
            if path == "-":
                return None, True
            body = _read_body_file(path)
            return (body, body is None)
        elif arg.startswith("--body-file="):
            path = arg[len("--body-file="):]
            if path == "-":
                return None, True
            body = _read_body_file(path)
            return (body, body is None)
        elif arg == "--input":
            if index >= len(argv):
                return None, True
            path = argv[index]
            index += 1
            if path == "-":
                return None, True
            body = _read_body_file(path)
            return (body, body is None)
        elif arg.startswith("--input="):
            path = arg[len("--input="):]
            if path == "-":
                return None, True
            body = _read_body_file(path)
            return (body, body is None)
        else:
            continue

        if key in {"-b", "--body"} or (isinstance(key, str) and key.startswith("--body")):
            if value == "-":
                return None, True
            return value, False

        raw = value
        if raw == "-":
            return None, True
        if "=" in raw:
            field_name, field_value = raw.split("=", 1)
        else:
            field_name, field_value = None, raw
        if field_value.startswith("@"):
            if field_name != "body":
                continue
            path = field_value[1:]
            if path == "-":
                return None, True
            body = _read_body_file(path)
            return (body, body is None)
        if field_name == "body":
            return field_value, False
        # not a body field
    return None, False


_VALUE_FLAGS = {
    "-R", "--repo", "-b", "--body", "-F", "--body-file", "--body-file", "-t", "--title",
    "-m", "--milestone", "-T", "--template", "--reason", "-c", "--comment", "-e", "--editor",
    "--add-assignee", "--remove-assignee", "--add-label", "--remove-label", "--add-project",
    "--remove-project", "--add-reviewer", "--remove-reviewer",
}
_VALUE_FLAGS.update({
    "-f", "--raw-field", "--field", "--input", "-H", "--header", "-X", "--method",
    "--hostname", "--cache", "-q", "--jq", "-p", "--preview", "--template",
})


def _positional_after(argv, start):
    index = start
    while index < len(argv):
        arg = argv[index]
        index += 1
        if arg == "--":
            if index < len(argv):
                return argv[index]
            return None
        if not arg.startswith("-"):
            return arg
        key = arg.split("=", 1)[0]
        if key in _VALUE_FLAGS and "=" not in arg:
            if index < len(argv):
                index += 1
            continue
        if arg.startswith("-R") and arg != "-R" and not arg.startswith("--repo="):
            continue
        if arg.startswith("-X") and arg != "-X" and not arg.startswith("--method="):
            continue
        if arg.startswith("-q") and arg != "-q" and not arg.startswith("--jq="):
            continue
        if arg.startswith("-f") and arg != "-f" and not arg.startswith("--raw-field="):
            continue
        if arg.startswith("-F") and arg != "-F" and not arg.startswith("--field="):
            continue
        if arg.startswith("-b") and arg != "-b" and not arg.startswith("--body="):
            continue
    return None


def _mutation_kind(argv):
    if not argv:
        return None
    cmd = argv[0]
    if cmd == "api":
        info = _api_endpoint_info(argv[1:])
        if not info:
            return None
        method = info["method"]
        path = info["path"]
        parts = [p for p in path.split("/") if p]
        # comment mutation: repos/O/R/issues/comments/<id>
        if len(parts) == 6 and parts[0].lower() == "repos" and parts[3].lower() == "issues" and parts[4].lower() == "comments":
            owner, repo, comment_id = parts[1], parts[2], parts[5]
            if method in {"PATCH", "PUT"}:
                body, unknown = _extract_body(argv[1:])
                return {
                    "kind": "comment_update",
                    "owner": owner,
                    "repo": repo,
                    "comment_id": comment_id,
                    "body": body,
                    "body_unknown": unknown,
                }
            if method == "DELETE":
                return {
                    "kind": "comment_delete",
                    "owner": owner,
                    "repo": repo,
                    "comment_id": comment_id,
                    "body": None,
                    "body_unknown": False,
                }
        # issue comments create: repos/O/R/issues/<n>/comments
        if len(parts) == 6 and parts[0].lower() == "repos" and parts[3].lower() == "issues" and parts[5].lower() == "comments":
            owner, repo, number = parts[1], parts[2], parts[4]
            if method == "POST":
                return {
                    "kind": "comment_create",
                    "owner": owner,
                    "repo": repo,
                    "number": number,
                    "body": None,
                    "body_unknown": False,
                }
        # issue update: repos/O/R/issues/<n>
        if len(parts) == 5 and parts[0].lower() == "repos" and parts[3].lower() == "issues":
            owner, repo, number = parts[1], parts[2], parts[4]
            if method in {"PATCH", "PUT"}:
                body, unknown = _extract_body(argv[1:])
                return {
                    "kind": "issue_update",
                    "owner": owner,
                    "repo": repo,
                    "number": number,
                    "body": body,
                    "body_unknown": unknown,
                }
        return None
    if cmd in {"issue", "pr"}:
        if len(argv) < 2:
            return None
        sub = argv[1]
        if sub not in {"edit", "comment"}:
            return None
        number = _positional_after(argv, 2)
        if not number:
            return None
        repo = _issue_repo(argv)
        if "/" not in repo:
            return None
        owner, repo_name = repo.split("/", 1)
        if sub == "edit":
            body, unknown = _extract_body(argv[2:])
            if body is None and not unknown:
                return {"kind": "issue_update_no_body", "owner": owner, "repo": repo_name, "number": number, "body": None, "body_unknown": False, "resource": cmd}
            return {
                "kind": "issue_update",
                "owner": owner,
                "repo": repo_name,
                "number": number,
                "body": body,
                "body_unknown": unknown,
                "resource": cmd,
            }
        body, unknown = _extract_body(argv[2:])
        return {
            "kind": "comment_create",
            "owner": owner,
            "repo": repo_name,
            "number": number,
            "body": None,
            "body_unknown": False,
            "resource": cmd,
        }
    return None


def _same_repo(owner, repo, target_repo):
    return _normalise_repo(f"{owner}/{repo}") == _normalise_repo(target_repo)


def _key_targets_comment_list(key, owner, repo, number=None):
    try:
        obj = json.loads(key)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    argv = obj.get("argv")
    if not isinstance(argv, list) or not argv:
        return False
    if argv[0] != "api":
        return False
    info = _api_endpoint_info(argv[1:])
    if not info:
        return False
    path = info["path"].lower()
    owner_l = owner.lower()
    repo_l = repo.lower()
    if number is not None:
        return path == f"repos/{owner_l}/{repo_l}/issues/{str(number).lower()}/comments"
    # any comment list for repo
    if path == f"repos/{owner_l}/{repo_l}/issues/comments":
        return True
    m = re.fullmatch(rf"repos/{re.escape(owner_l)}/{re.escape(repo_l)}/issues/[^/]+/comments", path)
    return bool(m)


def _key_targets_issue_or_pr_list_or_search(key, owner, repo):
    try:
        obj = json.loads(key)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if _normalise_repo(obj.get("repo")) != _normalise_repo(f"{owner}/{repo}"):
        return False
    argv = obj.get("argv")
    if not isinstance(argv, list) or not argv:
        return False
    cmd = argv[0]
    if cmd in {"issue", "pr"} and len(argv) >= 2 and argv[1] == "list":
        return True
    if cmd == "search":
        # conservative: drop all same-repo search reads
        return True
    return False


def _key_targets_same_resource(key, owner, repo, resource_kind, resource_id, canonical_key):
    if key == canonical_key:
        return False
    try:
        obj = json.loads(key)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if _normalise_repo(obj.get("repo")) != _normalise_repo(f"{owner}/{repo}"):
        return False
    argv = obj.get("argv")
    if not isinstance(argv, list) or not argv or argv[0] != "api":
        return False
    info = _api_endpoint_info(argv[1:])
    if not info:
        return False
    path = info["path"].lower()
    owner_l = owner.lower()
    repo_l = repo.lower()
    if resource_kind == "comment":
        return path == f"repos/{owner_l}/{repo_l}/issues/comments/{str(resource_id).lower()}"
    if resource_kind == "issue":
        return path == f"repos/{owner_l}/{repo_l}/issues/{str(resource_id).lower()}"
    return False


def _canonical_comment_key(owner, repo, comment_id):
    return _cache_key(["api", f"repos/{owner}/{repo}/issues/comments/{comment_id}", "--jq", ".body"], f"{owner}/{repo}")


def _canonical_issue_key(owner, repo, number):
    return _cache_key(["api", f"repos/{owner}/{repo}/issues/{number}", "--jq", ".body"], f"{owner}/{repo}")


def _canonical_issue_view_key(owner, repo, number):
    return _cache_key(["issue", "view", str(number), "-R", f"{owner}/{repo}", "--json", "body", "--jq", ".body"], f"{owner}/{repo}")


def _canonical_pr_view_key(owner, repo, number):
    return _cache_key(["pr", "view", str(number), "-R", f"{owner}/{repo}", "--json", "body", "--jq", ".body"], f"{owner}/{repo}")


def _apply_mutation_effect(cache, mutation):
    if not isinstance(cache, dict) or not mutation:
        return cache
    kind = mutation.get("kind")
    owner = mutation.get("owner")
    repo = mutation.get("repo")
    now = _now_utc()
    ttl = _ttl_seconds()
    if kind == "comment_update":
        comment_id = mutation.get("comment_id")
        canonical = _canonical_comment_key(owner, repo, comment_id)
        for key in list(cache.keys()):
            if _key_targets_same_resource(key, owner, repo, "comment", comment_id, canonical):
                cache.pop(key, None)
            elif _key_targets_comment_list(key, owner, repo, number=None):
                cache.pop(key, None)
        body = mutation.get("body")
        if body is not None and not mutation.get("body_unknown"):
            cache[canonical] = {
                "stdout": body + "\n",
                "returncode": 0,
                "cached_at": _format_rfc3339(now),
                "ttl_seconds": ttl,
            }
        return cache
    if kind == "comment_delete":
        comment_id = mutation.get("comment_id")
        canonical = _canonical_comment_key(owner, repo, comment_id)
        for key in list(cache.keys()):
            if _key_targets_same_resource(key, owner, repo, "comment", comment_id, canonical) or key == canonical:
                cache.pop(key, None)
            elif _key_targets_comment_list(key, owner, repo, number=None):
                cache.pop(key, None)
        return cache
    if kind == "comment_create":
        for key in list(cache.keys()):
            if _key_targets_comment_list(key, owner, repo, number=None):
                cache.pop(key, None)
        return cache
    if kind in {"issue_update", "issue_update_no_body"}:
        number = mutation.get("number")
        canonical = _canonical_issue_key(owner, repo, number)
        for key in list(cache.keys()):
            if _key_targets_same_resource(key, owner, repo, "issue", number, canonical):
                cache.pop(key, None)
            elif _key_targets_comment_list(key, owner, repo, number=number):
                cache.pop(key, None)
            elif _key_targets_issue_or_pr_list_or_search(key, owner, repo):
                cache.pop(key, None)
        body = mutation.get("body")
        if kind == "issue_update" and body is not None and not mutation.get("body_unknown"):
            entry = {
                "stdout": body + "\n",
                "returncode": 0,
                "cached_at": _format_rfc3339(now),
                "ttl_seconds": ttl,
            }
            cache[canonical] = dict(entry)
            cache[_canonical_issue_view_key(owner, repo, number)] = dict(entry)
            if mutation.get("resource") == "pr":
                cache[_canonical_pr_view_key(owner, repo, number)] = dict(entry)
        return cache
    return cache


def _emit_result(stdout_bytes, stderr_bytes, returncode):
    if stdout_bytes:
        sys.stdout.buffer.write(stdout_bytes)
        sys.stdout.flush()
    if stderr_bytes:
        sys.stderr.buffer.write(stderr_bytes)
        sys.stderr.flush()
    return int(returncode)


def _run_real(backend, argv):
    try:
        result = _backend_run(backend, argv, capture=True)
    except OSError as error:
        raise
    return result.stdout, result.stderr, int(result.returncode)


def _store_entry(cache, key, stdout_bytes, returncode):
    try:
        stdout = stdout_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return cache, False
    cache[key] = {
        "stdout": stdout,
        "returncode": int(returncode),
        "cached_at": _format_rfc3339(_now_utc()),
        "ttl_seconds": _ttl_seconds(),
    }
    return cache, True


def handle(argv, backend):
    """Return an int exit code if the cache handled the command, else None."""
    try:
        if not argv:
            return None
        mutation = _mutation_kind(argv)
        is_read = _is_cacheable_read(argv)
        if not is_read and mutation is None:
            return None
        if _needs_stdin(argv):
            return None

        repo = _issue_repo(argv)
        # Avoid backend I/O (and thus stdin consumption) when no cache issue is
        # configured; only explicit GH_CACHE_ISSUE or explicit ISSUE_REPOSITORY
        # enables resolution.
        if not os.environ.get("GH_CACHE_ISSUE", "").strip() and not os.environ.get("ISSUE_REPOSITORY", "").strip():
            return None
        cache_issue = _resolve_cache_issue(backend, repo)
        if not cache_issue:
            return None

        # Mutation interception: run for real, then update cache.
        if mutation is not None and not is_read:
            stdout, stderr, returncode = _run_real(backend, argv)
            if returncode == 0:
                try:
                    cache = _load_effective_cache(backend, repo, cache_issue)
                    baseline = dict(cache)
                    cache = _apply_mutation_effect(cache, mutation)
                    _record_mutation(mutation, baseline)
                    cache = _prune_to_limit(cache)
                    _save_local_cache(cache)
                    # merge into issue cache
                    remote = _read_issue_cache(backend, repo, cache_issue)
                    merged = _merge_caches(remote, cache, _now_utc())
                    merged = _apply_mutation_effect(merged, mutation)
                    merged = _prune_to_limit(merged)
                    if _write_issue_cache(backend, repo, cache_issue, merged):
                        _save_local_cache(merged)
                    else:
                        _save_local_cache(merged)
                except Exception as error:
                    _stderr(f"cache update failed: {error}")
            return _emit_result(stdout, stderr, returncode)

        # Read path
        key = _cache_key(argv, repo)
        cache = _load_effective_cache(backend, repo, cache_issue)
        entry = cache.get(key)
        now = _now_utc()
        if isinstance(entry, dict) and _entry_fresh(entry, now):
            return _emit_result(entry["stdout"].encode("utf-8"), b"", entry["returncode"])

        # miss or expired: run backend
        try:
            stdout, stderr, returncode = _run_real(backend, argv)
        except OSError as error:
            if isinstance(entry, dict) and _is_stale_entry(entry):
                return _emit_result(entry["stdout"].encode("utf-8"), b"", entry["returncode"])
            raise

        if returncode == 0:
            cache, stored = _store_entry(cache, key, stdout, returncode)
            if stored:
                cache = _prune_to_limit(cache)
                _save_local_cache(cache)
                try:
                    remote = _read_issue_cache(backend, repo, cache_issue)
                    merged = _merge_caches(remote, cache, _now_utc())
                    if _write_issue_cache(backend, repo, cache_issue, merged):
                        _save_local_cache(merged)
                    else:
                        # keep local merged anyway
                        _save_local_cache(merged)
                except Exception as error:
                    _stderr(f"cache write failed: {error}")
            return _emit_result(stdout, stderr, returncode)

        # failure: serve stale if exists
        if isinstance(entry, dict) and _is_stale_entry(entry):
            _stderr("backend failed; serving stale cache entry")
            return _emit_result(entry["stdout"].encode("utf-8"), b"", entry["returncode"])

        return _emit_result(stdout, stderr, returncode)
    except Exception as error:
        _stderr(f"cache bypassed: {error}")
        return None
