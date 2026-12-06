#!/usr/bin/env python3

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile


def run_opencode(*args) -> str:
    env = dict(os.environ)
    return subprocess.run(
        ["opencode", *args], check=True, capture_output=True, text=True, env=env
    ).stdout


def run_opencode_to_file(*args, path: str) -> None:
    env = dict(os.environ)
    with open(path, "w") as out:
        subprocess.run(["opencode", *args], stdout=out, check=True, env=env)


def compact_json(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def as_text(value) -> str:
    return value if isinstance(value, str) else compact_json(value)


def trunc(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


SECRET_PATTERNS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
]


def redact(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text.replace("::stop-commands::", "[stop-commands]").replace("::add-mask::", "[add-mask]")


def iter_content_parts(message):
    parts = message.get("content")
    if parts is None:
        parts = message.get("parts")
    return parts if isinstance(parts, list) else []


def tool_part_name(part):
    return part.get("name") or part.get("tool") or "unknown"


def tool_output_text(state):
    output = state.get("output")
    if output is not None:
        return as_text(output)
    chunks = state.get("content")
    if isinstance(chunks, list):
        return "".join(
            chunk.get("text") or ""
            for chunk in chunks
            if isinstance(chunk, dict) and chunk.get("type") == "text"
        )
    return ""


def render_transcript(session: dict, session_id: str, label: str = "Subagent transcript") -> list[str]:
    agent = (session.get("info") or {}).get("agent") or "subagent"
    lines = [f"--- {label}: {agent} ({session_id}) ---"]
    for message in session.get("messages") or []:
        for part in iter_content_parts(message):
            part_type = part.get("type")
            if part_type == "text" and len(part.get("text") or "") > 0:
                lines.append(f"[{agent}] {part['text']}")
            elif part_type == "tool" and tool_part_name(part) not in {"task", "subagent"}:
                state = part.get("state") or {}
                line = f"[{agent}:tool] {tool_part_name(part)} {trunc(compact_json(state.get('input') or {}), 200)}"
                if state.get("status") == "completed":
                    output = tool_output_text(state)
                    if len(output) > 0:
                        line += "\n  output: " + trunc(output, 500)
                lines.append(line)
    return [redact(line) for line in lines]


AGENT_LABELS = {
    "[Build Agent]",
    "[Refiner Agent]",
    "[Planner Agent]",
    "[Tester Agent]",
    "[Review Agent]",
}


def child_session_ids(root_export: dict) -> list[str]:
    ids = set()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "tool" and tool_part_name(node) in {"subagent", "task"}:
                state = node.get("state") or {}
                if state.get("status") not in {"running", "in-flight"}:
                    metadata = state.get("metadata") or {}
                    session_id = metadata.get("sessionID") or metadata.get("sessionId")
                    if session_id:
                        ids.add(session_id)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(root_export)
    return sorted(ids)


def inline_agent_segments(root_export: dict) -> list[tuple[str, dict]]:
    root_agent = (root_export.get("info") or {}).get("agent")
    segments = []
    for message in root_export.get("messages") or []:
        if message.get("type") != "assistant":
            continue
        parts = iter_content_parts(message)
        agent_name = (message.get("info") or {}).get("agent")
        original_agent = agent_name
        for part in parts:
            if part.get("type") != "text":
                continue
            for label in AGENT_LABELS:
                if label in (part.get("text") or ""):
                    agent_name = label.strip("[]")
                    break
            if agent_name != original_agent:
                break
        if agent_name and agent_name != root_agent:
            pseudo = {"info": {"agent": agent_name}, "messages": [{"content": parts}]}
            segments.append((agent_name, pseudo))
    seen = set()
    deduped = []
    for agent_name, pseudo in segments:
        if agent_name not in seen:
            seen.add(agent_name)
            deduped.append((agent_name, pseudo))
    return deduped


def coordinator_session_id(sessions, title: str) -> str | None:
    matches = [session for session in sessions or [] if session.get("title") == title]
    cwd = os.getcwd()
    for session in matches:
        if session.get("directory") == cwd:
            return session.get("id")
    return matches[0].get("id") if matches else None


def main() -> int:
    title = os.environ.get("COORDINATOR_SESSION_TITLE", "coordinator-run")
    try:
        sessions = json.loads(run_opencode("session", "list", "--format", "json"))
        root_id = coordinator_session_id(sessions, title)
    except Exception:
        sessions = []
        root_id = None
    if not root_id:
        print("No coordinator session found; skipping subagent transcripts.")
        return 0

    root_export = None
    root_export_size = 0
    root_tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            root_tmp_path = tmp.name
        run_opencode_to_file("session", "export", root_id, path=root_tmp_path)
        root_export_size = os.path.getsize(root_tmp_path)
        with open(root_tmp_path) as f:
            root_export = json.load(f)
    except json.JSONDecodeError as e:
        try:
            root_export_size = os.path.getsize(root_tmp_path) if root_tmp_path and os.path.exists(root_tmp_path) else 0
        except OSError:
            root_export_size = 0
        last_valid = "N/A"
        repaired = None
        if root_tmp_path and os.path.exists(root_tmp_path):
            try:
                with open(root_tmp_path, "r") as rf:
                    raw = rf.read()
                pos = getattr(e, "pos", 0) or 0
                prefix = raw[:pos] if pos else raw
                bases = []
                stripped = prefix.rstrip().rstrip(",")
                if stripped not in bases:
                    bases.append(stripped)
                if "}," in prefix:
                    head, _ = prefix.rsplit("},", 1)
                    cand = (head + "}").rstrip().rstrip(",")
                    if cand not in bases:
                        bases.append(cand)
                tried = set()
                for base in bases:
                    for suffix in ["}", "}}", "]}", "]}}", "]}}}", "]}"]:
                        candidate = base + suffix
                        if candidate in tried:
                            continue
                        tried.add(candidate)
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict) and "messages" in parsed:
                                repaired = parsed
                                last_valid = str(len(parsed.get("messages", [])) - 1)
                                break
                        except Exception:
                            continue
                    if repaired is not None:
                        break
                if repaired is None:
                    last_valid = str(max(prefix.count('"messages"'), prefix.count('"content"')))
            except Exception:
                last_valid = "N/A"
        msg = f"COORDINATOR_SESSION_TITLE={title} found={root_id is not None} total_sessions={len(sessions) if isinstance(sessions, list) else 'N/A'} root_export_bytes={root_export_size} last_valid_index={last_valid} error={e}"
        print(msg, file=sys.stderr)
        if repaired is not None:
            root_export = repaired
        else:
            root_export = None
    except Exception as e:
        try:
            root_export_size = os.path.getsize(root_tmp_path) if root_tmp_path and os.path.exists(root_tmp_path) else root_export_size
        except OSError:
            pass
        msg = f"COORDINATOR_SESSION_TITLE={title} found={root_id is not None} total_sessions={len(sessions) if isinstance(sessions, list) else 'N/A'} root_export_bytes={root_export_size} error={e}"
        print(msg, file=sys.stderr)
        root_export = None
    finally:
        if root_tmp_path and os.path.exists(root_tmp_path):
            try:
                os.unlink(root_tmp_path)
            except OSError:
                pass

    child_ids = []
    if root_export is not None:
        try:
            child_ids = child_session_ids(root_export)
        except Exception as e:
            print(f"Child session ID extraction failed: {e}", file=sys.stderr)
            child_ids = []

    token = secrets.token_hex(32)
    print(f"::stop-commands::{token}")
    try:
        if root_export is not None:
            for line in render_transcript(root_export, root_id, label="Coordinator transcript"):
                print(line)
        else:
            print("--- Coordinator transcript: export failed ---")

        inline_segments = []
        if root_export is not None:
            inline_segments = inline_agent_segments(root_export)

        if not child_ids and not inline_segments:
            print("(No subagents were spawned.)")
        else:
            visited = {root_id}
            queue = list(child_ids)
            while queue:
                child_id = queue.pop(0)
                if child_id in visited:
                    continue
                visited.add(child_id)
                child_tmp_path = None
                try:
                    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
                        child_tmp_path = tmp.name
                    run_opencode_to_file("session", "export", child_id, path=child_tmp_path)
                    with open(child_tmp_path) as f:
                        child_export = json.load(f)
                    for line in render_transcript(child_export, child_id):
                        print(line)
                    for grandchild_id in child_session_ids(child_export):
                        if grandchild_id not in visited:
                            queue.append(grandchild_id)
                except Exception:
                    print(f"Subagent transcript export failed for {child_id}", file=sys.stderr)
                finally:
                    if child_tmp_path and os.path.exists(child_tmp_path):
                        try:
                            os.unlink(child_tmp_path)
                        except OSError:
                            pass

            for agent_name, pseudo in inline_segments:
                pseudo_id = f"inline-{agent_name.lower().replace(' ', '-')}-segment"
                for line in render_transcript(pseudo, pseudo_id, label=f"Inline agent segment: {agent_name}"):
                    print(line)

        if root_export is None:
            print(f"COORDINATOR_SESSION_TITLE={title} found={root_id is not None} total_sessions={len(sessions) if isinstance(sessions, list) else 'N/A'} root_export_bytes={root_export_size} messages=N/A", file=sys.stderr)
        elif not child_ids:
            msg_count = len(root_export.get("messages", [])) if isinstance(root_export, dict) else 0
            print(f"COORDINATOR_SESSION_TITLE={title} found={root_id is not None} total_sessions={len(sessions) if isinstance(sessions, list) else 'N/A'} root_export_bytes={root_export_size} messages={msg_count}", file=sys.stderr)
    finally:
        print(f"::{token}::")
    return 0


def demo() -> None:
    session = {
        "info": {"agent": "planner"},
        "messages": [
            {
                "type": "assistant",
                "content": [
                    {"type": "text", "text": "hello"},
                    {"type": "reasoning", "text": "hidden"},
                    {
                        "type": "tool",
                        "name": "bash",
                        "state": {
                            "status": "completed",
                            "input": {"command": "echo hi"},
                            "content": [{"type": "text", "text": "output here"}],
                        },
                    },
                ],
            }
        ],
    }
    lines = render_transcript(session, "ses_demo")
    assert any("hello" in line for line in lines)
    assert any("planner" in line for line in lines)
    assert any("output here" in line for line in lines)
    assert not any("hidden" in line for line in lines)
    root = {
        "info": {"agent": "coordinator"},
        "messages": [
            {
                "type": "assistant",
                "content": [
                    {
                        "type": "tool",
                        "name": "subagent",
                        "state": {"status": "completed", "metadata": {"sessionID": "ses_child"}},
                    },
                    {"type": "text", "text": "[Build Agent] done"},
                ],
            }
        ],
    }
    ids = child_session_ids(root)
    assert ids == ["ses_child"], f"child_ids miss spawned agents: {ids}"
    segments = inline_agent_segments(root)
    assert len(segments) == 1
    assert segments[0][0] == "Build Agent"
    print("demo: OK")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--demo":
        demo()
    else:
        sys.exit(main())
