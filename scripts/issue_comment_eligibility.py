import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def _timestamp(value):
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _comments(value):
    if isinstance(value, list):
        for item in value:
            yield from _comments(item)
    elif isinstance(value, dict):
        yield value


def eligible_comments(comments, after, agent_login):
    boundary = _timestamp(after)
    if boundary is None:
        return []
    agent_login = agent_login.casefold()
    result = []
    for comment in _comments(comments):
        created_at = _timestamp(comment.get("created_at"))
        user = comment.get("user") or {}
        login = str(user.get("login") or "")
        body = str(comment.get("body") or "")
        if (
            created_at is None
            or created_at <= boundary
            or login.casefold() == agent_login
            or login.casefold().endswith("[bot]")
            or str(user.get("type") or "").casefold() == "bot"
            or "<!-- agent-progress -->" in body
        ):
            continue
        result.append(comment)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--comments", required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--agent-login", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    raw_comments = Path(args.comments).read_text(encoding="utf-8").strip()
    comments = json.loads(raw_comments) if raw_comments else []
    result = eligible_comments(comments, args.after, args.agent_login)
    Path(args.output).write_text(json.dumps(result), encoding="utf-8")
    return 0 if result else 1


if __name__ == "__main__":
    raise SystemExit(main())
