import json
import os
import re
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

import dump_subagent_transcripts


@pytest.fixture(autouse=True)
def _isolate_session_db(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENCODE_SESSION_DB", str(tmp_path / "missing.db"))


class TestRenderTranscript:
    def test_renders_text_parts(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [
                {"parts": [{"type": "text", "text": "done reading the docs"}]}
            ],
        }
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
            "[planner] done reading the docs",
        ]

    def test_renders_tool_calls_with_truncated_input(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [
                {
                    "parts": [
                        {
                            "type": "tool",
                            "tool": "bash",
                            "state": {
                                "status": "running",
                                "input": {"command": "echo " + "x" * 300},
                            },
                        }
                    ]
                }
            ],
        }
        compact_input = '{"command":"echo ' + "x" * 300 + '"}'
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
            "[planner:tool] bash " + compact_input[:200] + "...[truncated]",
        ]

    def test_renders_tool_output_truncated(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [
                {
                    "parts": [
                        {
                            "type": "tool",
                            "tool": "bash",
                            "state": {
                                "status": "completed",
                                "input": {"command": "echo hi"},
                                "output": "y" * 700,
                            },
                        }
                    ]
                }
            ],
        }
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
            '[planner:tool] bash {"command":"echo hi"}\n  output: '
            + "y" * 500
            + "...[truncated]",
        ]

    def test_skips_reasoning_parts(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [
                {
                    "parts": [
                        {"type": "reasoning", "text": "hidden-chain-of-thought"},
                        {"type": "text", "text": "visible summary"},
                    ]
                }
            ],
        }
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
            "[planner] visible summary",
        ]

    def test_skips_task_parts(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [
                {
                    "parts": [
                        {
                            "type": "tool",
                            "tool": "task",
                            "state": {
                                "status": "completed",
                                "metadata": {"sessionId": "ses_grand"},
                                "output": "grandchild done",
                            },
                        },
                        {"type": "text", "text": "delegated work"},
                    ]
                }
            ],
        }
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
            "[planner] delegated work",
        ]

    def test_skips_empty_text(self):
        session = {
            "info": {"agent": "planner"},
            "messages": [{"parts": [{"type": "text", "text": ""}, {"type": "text"}]}],
        }
        assert dump_subagent_transcripts.render_transcript(session, "ses_child1") == [
            "--- Subagent transcript: planner (ses_child1) ---",
        ]

    def test_coordinator_render_labels_message_agent(self):
        session = {
            "info": {"agent": "coordinator"},
            "messages": [
                {
                    "agent": "planner",
                    "content": [
                        {"type": "text", "text": "planned it"},
                        {
                            "type": "tool",
                            "name": "bash",
                            "state": {
                                "status": "completed",
                                "input": {"command": "echo hi"},
                            },
                        },
                    ],
                },
                {"content": [{"type": "text", "text": "coordinated"}]},
            ],
        }
        lines = dump_subagent_transcripts.render_transcript(
            session, "ses_root", label="Coordinator transcript"
        )
        assert lines[0] == "--- Coordinator transcript: coordinator (ses_root) ---"
        assert "[planner] planned it" in lines
        assert '[planner:tool] bash {"command":"echo hi"}' in lines
        assert "[coordinator] coordinated" in lines


class TestMain:
    def test_no_coordinator_session_prints_note(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_other", "title": "unrelated"}])
        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode", lambda *args: sessions
        )
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "No coordinator session found; skipping subagent transcripts." in out
        assert "::stop-commands::" not in out

    def test_no_subagents_prints_note(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_root", "title": "coordinator-run"}])
        root_export = {
            "info": {"agent": "coordinator"},
            "messages": [{"parts": [{"type": "text", "text": "all by myself"}]}],
        }

        def fake_run_opencode(*args):
            if args[:2] == ("session", "list"):
                return sessions
            return json.dumps(root_export)

        def fake_run_opencode_to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(fake_run_opencode(*args))

        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", fake_run_opencode)
        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode_to_file", fake_run_opencode_to_file
        )
        assert dump_subagent_transcripts.main() == 0
        out_lines = capsys.readouterr().out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", out_lines[0])
        token = out_lines[0].removeprefix("::stop-commands::")
        assert out_lines[-1] == f"::{token}::"
        assert "--- Coordinator transcript: coordinator (ses_root) ---" in out_lines
        assert "[coordinator] all by myself" in out_lines
        assert "(No subagents were spawned.)" in out_lines

    def test_renders_inline_agent_without_child_metadata(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_root", "title": "coordinator-run"}])
        root_export = {
            "info": {"agent": "coordinator"},
            "messages": [
                {"parts": [{"type": "text", "text": "[Build Agent] complete"}]}
            ],
        }

        def fake_run_opencode(*args):
            if args[0] == "session":
                return sessions
            return json.dumps(root_export)

        def fake_run_opencode_to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(fake_run_opencode(*args))

        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", fake_run_opencode)
        monkeypatch.setattr(
            dump_subagent_transcripts,
            "run_opencode_to_file",
            fake_run_opencode_to_file,
            raising=False,
        )
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "--- Inline agent segment: Build Agent" in out
        inline_output = out.split("--- Inline agent segment: Build Agent", 1)[1]
        assert "[Build Agent] [Build Agent] complete" in inline_output
        assert "(No subagents were spawned.)" not in out

    def test_renders_child_transcripts_fenced(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_root", "title": "coordinator-run"}])
        root_export = {
            "info": {"agent": "coordinator"},
            "messages": [
                {
                    "parts": [
                        {"type": "text", "text": "delegating now"},
                        {
                            "type": "tool",
                            "tool": "task",
                            "state": {
                                "status": "completed",
                                "metadata": {"sessionId": "ses_child1"},
                            },
                        },
                    ]
                }
            ],
        }
        child_export = {
            "info": {"agent": "planner"},
            "messages": [
                {"parts": [{"type": "reasoning", "text": "hidden-chain-of-thought"}]},
                {
                    "parts": [
                        {
                            "type": "tool",
                            "tool": "bash",
                            "state": {
                                "status": "completed",
                                "input": {"command": "echo " + "x" * 300},
                                "output": "y" * 700,
                            },
                        }
                    ]
                },
                {
                    "parts": [
                        {
                            "type": "tool",
                            "tool": "task",
                            "state": {
                                "status": "completed",
                                "metadata": {"sessionId": "ses_grand"},
                                "output": "grandchild done",
                            },
                        }
                    ]
                },
                {"parts": [{"type": "text", "text": "done reading the docs"}]},
            ],
        }
        exports = {"ses_root": root_export, "ses_child1": child_export}

        def fake_run_opencode(*args):
            if args[:2] == ("session", "list"):
                return sessions
            return json.dumps(exports[args[2]])

        def fake_run_opencode_to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(fake_run_opencode(*args))

        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", fake_run_opencode)
        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode_to_file", fake_run_opencode_to_file
        )
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        out_lines = out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", out_lines[0])
        token = out_lines[0].removeprefix("::stop-commands::")
        assert out_lines[-1] == f"::{token}::"
        compact_input = '{"command":"echo ' + "x" * 300 + '"}'
        assert out_lines[1:-1] == [
            "--- Coordinator transcript: coordinator (ses_root) ---",
            "[coordinator] delegating now",
            "--- Subagent transcript: planner (ses_child1) ---",
            "[planner:tool] bash " + compact_input[:200] + "...[truncated]",
            "  output: " + "y" * 500 + "...[truncated]",
            "[planner] done reading the docs",
            "--- Subagent transcript: subagent (ses_grand) ---",
            "[subagent] grandchild done",
        ]
        assert "hidden-chain-of-thought" not in out
        assert ":tool] task" not in out

    def test_export_failure_prints_note(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_root", "title": "coordinator-run"}])

        def fake_run_opencode(*args):
            if args[:2] == ("session", "list"):
                return sessions
            raise subprocess.CalledProcessError(1, args)

        def fake_run_opencode_to_file(*args, path: str):
            raise subprocess.CalledProcessError(1, args)

        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", fake_run_opencode)
        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode_to_file", fake_run_opencode_to_file
        )
        assert dump_subagent_transcripts.main() == 0
        out_lines = capsys.readouterr().out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", out_lines[0])
        token = out_lines[0].removeprefix("::stop-commands::")
        assert out_lines[-1] == f"::{token}::"
        assert "--- Coordinator transcript: export failed ---" in out_lines
        assert "(No subagents were spawned.)" in out_lines


class TestRunOpencode:
    def test_runs_opencode_command(self, monkeypatch):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(stdout="out")

        monkeypatch.setattr(dump_subagent_transcripts.subprocess, "run", fake_run)
        assert dump_subagent_transcripts.run_opencode("session", "export", "ses_x") == "out"
        assert len(calls) == 1
        command, kwargs = calls[0]
        assert command == ["opencode", "session", "export", "ses_x"]
        assert kwargs["check"] is True
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True

    def test_raises_on_failure(self, monkeypatch):
        def fake_run(command, **kwargs):
            raise subprocess.CalledProcessError(1, command)

        monkeypatch.setattr(dump_subagent_transcripts.subprocess, "run", fake_run)
        with pytest.raises(subprocess.CalledProcessError):
            dump_subagent_transcripts.run_opencode("session", "list")


class TestRegression189:
    def test_main_exports_root_session_with_v2_syntax(self, monkeypatch, capsys):
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(
            dump_subagent_transcripts,
            "run_opencode",
            lambda *args: json.dumps([{"id": "ses_root", "title": "coordinator-run"}]),
        )
        export_calls = []

        def fake_run_opencode_to_file(*args, path: str):
            export_calls.append(args)
            with open(path, "w") as f:
                f.write('{"info": {}, "messages": []}')

        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode_to_file", fake_run_opencode_to_file
        )
        assert dump_subagent_transcripts.main() == 0
        assert export_calls == [("session", "export", "ses_root")]


    def test_run_opencode_to_file_writes_non_empty_output(self, monkeypatch, tmp_path):
        # Regression check for PR #17 / issue #189: run_opencode_to_file must write output
        def fake_run(command, **kwargs):
            out_path = kwargs.get("stdout")
            if out_path is not None:
                out_path.write('{"messages": [{"parts": [{"type":"text","text":"ok"}]}]}')
            return SimpleNamespace(stdout="")

        monkeypatch.setattr(dump_subagent_transcripts.subprocess, "run", fake_run)
        path = str(tmp_path / "mock.json")
        dump_subagent_transcripts.run_opencode_to_file("session", "export", "ses_mock", path=path)
        with open(path) as f:
            content = f.read()
        assert len(content) > 0
        assert "messages" in content

    def test_valid_session_does_not_report_false_no_subagents_or_export_failed(self, monkeypatch, capsys):
        # Fails if script reports false "no subagents spawned" or "export failed" for valid session
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        sessions = json.dumps([{"id": "ses_root", "title": "coordinator-run"}])
        root_export = {
            "info": {"agent": "coordinator"},
            "messages": [
                {
                    "parts": [
                        {"type": "text", "text": "delegating"},
                        {
                            "type": "tool",
                            "tool": "task",
                            "state": {
                                "status": "completed",
                                "metadata": {"sessionId": "ses_child1"},
                            },
                        },
                    ]
                }
            ],
        }
        child_export = {
            "info": {"agent": "planner"},
            "messages": [{"parts": [{"type": "text", "text": "done"}]}],
        }
        exports = {"ses_root": root_export, "ses_child1": child_export}

        def fake_run_opencode(*args):
            if args[:2] == ("session", "list"):
                return sessions
            return json.dumps(exports.get(args[2], {}))

        def fake_run_opencode_to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(fake_run_opencode(*args))

        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", fake_run_opencode)
        monkeypatch.setattr(
            dump_subagent_transcripts, "run_opencode_to_file", fake_run_opencode_to_file
        )
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "(No subagents were spawned.)" not in out
        assert "--- Coordinator transcript: export failed ---" not in out
        assert "--- Subagent transcript: planner (ses_child1) ---" in out
        assert "[planner] done" in out


def v2_text(text):
    return {"type": "text", "text": text}


def v2_reasoning(text):
    return {"type": "reasoning", "text": text}


def v2_tool(name, state):
    return {"type": "tool", "name": name, "state": state}


def v2_assistant(*parts):
    return {"type": "assistant", "content": list(parts)}


def v2_session(agent, *messages):
    return {"info": {"agent": agent}, "messages": list(messages)}


def v2_subagent(session_id, status="completed", key="sessionID"):
    return v2_tool("subagent", {"status": status, "metadata": {key: session_id}})


def fake_opencode(exports, sessions=None):
    if sessions is None:
        sessions = [
            {"id": "ses_root", "title": "coordinator-run", "directory": os.getcwd()}
        ]

    def run(*args):
        if args[:2] == ("session", "list"):
            return json.dumps(sessions)
        return json.dumps(exports[args[2]])

    def to_file(*args, path: str):
        with open(path, "w") as f:
            f.write(run(*args))

    return run, to_file


class TestV2Exports:
    def test_v2_render_text_tool_and_skips_reasoning(self):
        session = v2_session(
            "planner",
            v2_assistant(
                v2_reasoning("secret-chain"),
                v2_text("visible text"),
                v2_tool(
                    "bash",
                    {
                        "status": "completed",
                        "input": {"command": "echo hi"},
                        "content": [v2_text("tool output")],
                    },
                ),
            ),
        )
        lines = dump_subagent_transcripts.render_transcript(session, "ses_child")
        assert "[planner] visible text" in lines
        assert any("output: tool output" in line for line in lines)
        assert "secret-chain" not in "\n".join(lines)

    def test_v2_truncation_limits(self):
        session = v2_session(
            "planner",
            v2_assistant(
                v2_tool(
                    "bash",
                    {
                        "status": "completed",
                        "input": {"command": "x" * 300},
                        "content": [v2_text("y" * 700)],
                    },
                )
            ),
        )
        lines = dump_subagent_transcripts.render_transcript(session, "ses_child")
        joined = "\n".join(lines)
        compact = json.dumps({"command": "x" * 300}, separators=(",", ":"))
        assert "[planner:tool] bash " + compact[:200] + "...[truncated]" in joined
        assert "y" * 500 + "...[truncated]" in joined

    def test_child_ids_v2_and_legacy(self):
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_subagent("ses_b"),
                v2_subagent("ses_a", key="sessionId"),
                v2_subagent("ses_b"),
                v2_subagent("ses_running", status="running"),
                v2_subagent("ses_inflight", status="in-flight"),
            ),
        )
        assert dump_subagent_transcripts.child_session_ids(root) == [
            "ses_a",
            "ses_b",
            "ses_inflight",
            "ses_running",
        ]

    def test_nested_children_exported_once(self, monkeypatch, capsys):
        grand = v2_session("reviewer", v2_assistant(v2_text("grandchild answer")))
        child = v2_session(
            "planner",
            v2_assistant(v2_subagent("ses_grand"), v2_text("child answer")),
        )
        root = v2_session(
            "coordinator",
            v2_assistant(v2_subagent("ses_child"), v2_text("root answer")),
        )
        run, to_file = fake_opencode(
            {"ses_root": root, "ses_child": child, "ses_grand": grand}
        )
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert out.count("--- Subagent transcript: planner (ses_child) ---") == 1
        assert out.count("--- Subagent transcript: reviewer (ses_grand) ---") == 1
        assert "[planner] child answer" in out
        assert "[reviewer] grandchild answer" in out

    def test_running_child_session_is_exported(self, monkeypatch, capsys):
        child = v2_session(
            "planner",
            v2_assistant(
                v2_text("child answer"),
                v2_tool(
                    "bash",
                    {
                        "status": "completed",
                        "input": {},
                        "content": [v2_text("running child tool output")],
                    },
                ),
            ),
        )
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_subagent("ses_child", status="running"), v2_text("delegating")
            ),
        )
        run, to_file = fake_opencode({"ses_root": root, "ses_child": child})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "--- Subagent transcript: planner (ses_child) ---" in out
        assert "[planner] child answer" in out
        assert "running child tool output" in out

    def test_partial_child_export_keeps_earlier_messages(self, monkeypatch, capsys):
        child = v2_session(
            "planner",
            v2_assistant(v2_text("first child message")),
            v2_assistant(v2_text("second child message")),
        )
        truncated = json.dumps(child, separators=(",", ":"))[:-5]
        root = v2_session(
            "coordinator",
            v2_assistant(v2_subagent("ses_child")),
        )

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(
                    [
                        {
                            "id": "ses_root",
                            "title": "coordinator-run",
                            "directory": os.getcwd(),
                        }
                    ]
                )
            return json.dumps({"ses_root": root, "ses_child": child}[args[2]])

        def to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(truncated if args[2] == "ses_child" else run(*args))

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "[planner] first child message" in captured.out
        assert "Subagent transcript export partial for ses_child" in captured.err
        lines = captured.out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", lines[0])
        token = lines[0].removeprefix("::stop-commands::")
        assert lines[-1] == f"::{token}::"

    def test_inline_segment_fallback_without_child_sessions(self, monkeypatch, capsys):
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_text("[Review Agent] reviewed"),
                v2_tool(
                    "bash",
                    {
                        "status": "completed",
                        "input": {"command": "echo hi"},
                        "content": [v2_text("tool output")],
                    },
                ),
            ),
        )
        run, to_file = fake_opencode({"ses_root": root})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "Inline agent segment" not in out
        assert "inline-review-agent-segment) ---" not in out
        assert out.count("reviewed") == 1
        assert "[coordinator] [Review Agent] reviewed" in out
        assert "[Review Agent:tool]" not in out
        assert out.count("output: tool output") == 1

    def test_inline_fallback_does_not_duplicate_coordinator_text(
        self, monkeypatch, capsys
    ):
        root = v2_session(
            "coordinator",
            {"type": "assistant", "agent": "planner", "content": [v2_text("planned it")]},
        )
        run, to_file = fake_opencode({"ses_root": root})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert out.count("planned it") == 1
        assert "Inline agent segment" not in out

    def test_inline_segments_use_v2_message_agent_only(self):
        root = {
            "info": {"agent": "coordinator"},
            "messages": [
                {
                    "type": "assistant",
                    "agent": "planner",
                    "content": [v2_text("planned it")],
                },
                {
                    "type": "assistant",
                    "agent": "coordinator",
                    "content": [v2_text("[Review Agent] quoted")],
                },
            ],
        }
        segments = dump_subagent_transcripts.inline_agent_segments(root)
        assert [name for name, _ in segments] == ["planner"]

    def test_inline_segments_from_assistant_text(self):
        root = v2_session(
            "coordinator",
            v2_assistant(v2_text("[Build Agent] built it")),
            v2_assistant(v2_text("[Build Agent] built it again")),
            v2_assistant(v2_text("[Review Agent] reviewed")),
        )
        segments = dump_subagent_transcripts.inline_agent_segments(root)
        assert [name for name, _ in segments] == ["Build Agent", "Review Agent"]

    def test_core_integration(self, monkeypatch, capsys):
        child = v2_session(
            "planner",
            v2_assistant(
                v2_text("child answer"),
                v2_tool(
                    "bash",
                    {
                        "status": "completed",
                        "input": {},
                        "content": [v2_text("child tool output")],
                    },
                ),
            ),
        )
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_reasoning("hidden chain"),
                v2_text("coordinator text"),
                v2_subagent("ses_child"),
                v2_subagent("ses_child"),
                v2_text("[Review Agent] inline review text"),
            ),
        )
        run, to_file = fake_opencode({"ses_root": root, "ses_child": child})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        lines = capsys.readouterr().out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", lines[0])
        token = lines[0].removeprefix("::stop-commands::")
        assert lines[-1] == f"::{token}::"
        out = "\n".join(lines)
        assert "[coordinator] coordinator text" in out
        assert "[planner] child answer" in out
        assert "child tool output" in out
        assert "inline review text" in out
        assert out.count("inline review text") == 1
        assert "Inline agent segment" not in out
        assert "hidden chain" not in out
        assert "(No subagents were spawned.)" not in out
        assert out.count("child answer") == 1

    def test_missing_child_export_keeps_output_and_note(self, monkeypatch, capsys):
        task = v2_tool(
            "subagent",
            {
                "status": "completed",
                "metadata": {"sessionID": "ses_missing"},
                "content": [v2_text("<task_result>subagent final answer</task_result>")],
            },
        )
        root = v2_session(
            "coordinator",
            v2_assistant(v2_text("coordinator text"), task),
        )
        sessions = [
            {"id": "ses_root", "title": "coordinator-run", "directory": os.getcwd()}
        ]

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(sessions)
            raise subprocess.CalledProcessError(1, args)

        def to_file(*args, path: str):
            if args[2] == "ses_root":
                with open(path, "w") as f:
                    f.write(json.dumps(root))
            else:
                raise subprocess.CalledProcessError(1, args)

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "[coordinator] coordinator text" in captured.out
        assert "subagent final answer" in captured.out
        assert "--- Subagent transcript: subagent (ses_missing) ---" in captured.out
        assert "ses_missing" in captured.err
        assert "using parent task output fallback" in captured.err
        assert "(No subagents were spawned.)" not in captured.out

    def test_partial_root_export_keeps_messages_and_child_output(self, monkeypatch, capsys):
        child = v2_session("planner", v2_assistant(v2_text("child output")))
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_text("coordinator text"),
                v2_subagent("ses_child"),
            ),
        )
        truncated = json.dumps(root, separators=(",", ":"))[:-2]

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(
                    [
                        {
                            "id": "ses_root",
                            "title": "coordinator-run",
                            "directory": os.getcwd(),
                        }
                    ]
                )
            return json.dumps(child)

        def to_file(*args, path: str):
            with open(path, "w") as f:
                f.write(truncated if args[2] == "ses_root" else run(*args))

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "[coordinator] coordinator text" in out
        assert "[planner] child output" in out

    def test_partial_root_export_recovered_when_export_raises(
        self, monkeypatch, capsys
    ):
        secret = "ghp_" + "A" * 40
        child = v2_session("planner", v2_assistant(v2_text("child answer")))
        root = v2_session(
            "coordinator",
            v2_assistant(
                v2_text("coordinator text"),
                v2_subagent("ses_child"),
            ),
        )
        truncated = json.dumps(root, separators=(",", ":"))[:-2]

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(
                    [
                        {
                            "id": "ses_root",
                            "title": "coordinator-run",
                            "directory": os.getcwd(),
                        }
                    ]
                )
            return json.dumps(child)

        def to_file(*args, path: str):
            if args[2] == "ses_root":
                with open(path, "w") as f:
                    f.write(truncated)
                raise RuntimeError(
                    f"export exploded {secret} ::stop-commands::deadbeef"
                )
            with open(path, "w") as f:
                f.write(run(*args))

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "[coordinator] coordinator text" in captured.out
        assert "[planner] child answer" in captured.out
        assert "--- Coordinator transcript: export failed ---" not in captured.out
        assert "root_export_bytes=" in captured.err
        assert "recovered_messages=" in captured.err
        lines = captured.out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", lines[0])
        token = lines[0].removeprefix("::stop-commands::")
        assert lines[-1] == f"::{token}::"
        assert secret not in captured.err
        assert "::stop-commands::deadbeef" not in captured.err
        assert "[REDACTED]" in captured.err
        assert "[stop-commands]" in captured.err

    def test_partial_child_export_recovered_when_export_raises(
        self, monkeypatch, capsys
    ):
        grand = v2_session("reviewer", v2_assistant(v2_text("grandchild answer")))
        child = v2_session(
            "planner",
            v2_assistant(
                v2_text("first child message"),
                v2_subagent("ses_grand"),
            ),
            v2_assistant(v2_text("second child message")),
        )
        truncated = json.dumps(child, separators=(",", ":"))[:-5]
        root = v2_session(
            "coordinator",
            v2_assistant(v2_subagent("ses_child")),
        )

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(
                    [
                        {
                            "id": "ses_root",
                            "title": "coordinator-run",
                            "directory": os.getcwd(),
                        }
                    ]
                )
            return json.dumps({"ses_root": root, "ses_grand": grand}[args[2]])

        def to_file(*args, path: str):
            if args[2] == "ses_child":
                with open(path, "w") as f:
                    f.write(truncated)
                raise subprocess.CalledProcessError(1, args)
            with open(path, "w") as f:
                f.write(run(*args))

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert captured.out.count("[planner] first child message") == 1
        assert captured.out.count("[reviewer] grandchild answer") == 1
        assert "Subagent transcript export partial for ses_child" in captured.err
        assert "Subagent transcript export failed for ses_child" not in captured.err
        lines = captured.out.splitlines()
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", lines[0])
        token = lines[0].removeprefix("::stop-commands::")
        assert lines[-1] == f"::{token}::"

    def test_secret_safe_output(self, monkeypatch, capsys):
        secret = "ghp_" + "A" * 40
        root = v2_session("coordinator", v2_assistant(v2_text(f"token {secret}")))
        run, to_file = fake_opencode({"ses_root": root})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        lines = capsys.readouterr().out.splitlines()
        assert secret not in "\n".join(lines)
        assert "[REDACTED]" in "\n".join(lines)
        assert re.fullmatch(r"::stop-commands::[0-9a-f]{64}", lines[0])
        token = lines[0].removeprefix("::stop-commands::")
        assert lines[-1] == f"::{token}::"

    def test_title_isolation(self, monkeypatch, capsys):
        discovery = v2_session(
            "model-discovery", v2_assistant(v2_text("discovery secret text"))
        )
        coordinator = v2_session(
            "coordinator", v2_assistant(v2_text("coordinator visible text"))
        )
        sessions = [
            {"id": "ses_root", "title": "coordinator-run", "directory": "/elsewhere"},
            {"id": "ses_cwd", "title": "coordinator-run", "directory": os.getcwd()},
            {"id": "ses_discovery", "title": "model-discovery", "directory": os.getcwd()},
        ]
        run, to_file = fake_opencode(
            {
                "ses_root": discovery,
                "ses_cwd": coordinator,
                "ses_discovery": discovery,
            },
            sessions,
        )
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        out = capsys.readouterr().out
        assert "coordinator visible text" in out
        assert "discovery secret text" not in out


def make_session_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE session_v2 (id text primary key, parent_id text, time_created integer)"
    )
    conn.executemany(
        "INSERT INTO session_v2 (id, parent_id, time_created) VALUES (?, ?, ?)", rows
    )
    conn.commit()
    conn.close()


class TestDbDiscovery:
    def test_session_db_path_precedence(self, monkeypatch):
        monkeypatch.setenv("OPENCODE_SESSION_DB", "/explicit/opencode.db")
        assert dump_subagent_transcripts.session_db_path() == "/explicit/opencode.db"
        monkeypatch.delenv("OPENCODE_SESSION_DB")
        monkeypatch.setenv("XDG_DATA_HOME", "/xdg")
        assert (
            dump_subagent_transcripts.session_db_path() == "/xdg/opencode/opencode.db"
        )
        monkeypatch.delenv("XDG_DATA_HOME")
        assert dump_subagent_transcripts.session_db_path() == os.path.expanduser(
            "~/.local/share/opencode/opencode.db"
        )

    def test_db_children_are_merged_with_export_children(
        self, monkeypatch, capsys, tmp_path
    ):
        db = tmp_path / "opencode.db"
        make_session_db(db, [("ses_db", "ses_root", 1)])
        monkeypatch.setenv("OPENCODE_SESSION_DB", str(db))
        export_child = v2_session(
            "planner", v2_assistant(v2_text("export child answer"))
        )
        db_child = v2_session("reviewer", v2_assistant(v2_text("db child answer")))
        root = v2_session(
            "coordinator",
            v2_assistant(v2_subagent("ses_export"), v2_text("delegating")),
        )
        run, to_file = fake_opencode(
            {"ses_root": root, "ses_export": export_child, "ses_db": db_child}
        )
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "export child answer" in captured.out
        assert "db child answer" in captured.out
        assert "--- Subagent transcript: planner (ses_export) ---" in captured.out
        assert "--- Subagent transcript: reviewer (ses_db) ---" in captured.out
        assert "Child discovery: export=1 db=1" in captured.err

    def test_db_grandchildren_are_discovered_recursively(
        self, monkeypatch, capsys, tmp_path
    ):
        db = tmp_path / "opencode.db"
        make_session_db(
            db,
            [
                ("ses_child", "ses_root", 1),
                ("ses_grand", "ses_child", 2),
            ],
        )
        monkeypatch.setenv("OPENCODE_SESSION_DB", str(db))
        root = v2_session("coordinator", v2_assistant(v2_text("delegating")))
        grand = v2_session("reviewer", v2_assistant(v2_text("grandchild answer")))

        def run(*args):
            if args[:2] == ("session", "list"):
                return json.dumps(
                    [
                        {
                            "id": "ses_root",
                            "title": "coordinator-run",
                            "directory": os.getcwd(),
                        }
                    ]
                )
            if args[2] == "ses_child":
                raise subprocess.CalledProcessError(1, args)
            return json.dumps({"ses_root": root, "ses_grand": grand}[args[2]])

        def to_file(*args, path: str):
            if args[2] == "ses_child":
                raise subprocess.CalledProcessError(1, args)
            with open(path, "w") as f:
                f.write(run(*args))

        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "--- Subagent transcript: reviewer (ses_grand) ---" in captured.out
        assert "grandchild answer" in captured.out
        assert "Subagent transcript export failed for ses_child" in captured.err

    def test_db_unavailable_or_missing_table_falls_back(self, monkeypatch, tmp_path):
        broken = tmp_path / "broken.db"
        sqlite3.connect(broken).close()
        monkeypatch.setenv("OPENCODE_SESSION_DB", str(broken))
        assert dump_subagent_transcripts.db_child_session_ids("ses_root") == []
        monkeypatch.setenv("OPENCODE_SESSION_DB", str(tmp_path / "missing.db"))
        assert dump_subagent_transcripts.db_child_session_ids("ses_root") == []
        assert dump_subagent_transcripts.db_child_session_ids(None) == []


class TestTaskOutputFallback:
    def test_successful_child_export_suppresses_task_output_fallback(
        self, monkeypatch, capsys
    ):
        task = v2_tool(
            "subagent",
            {
                "status": "completed",
                "metadata": {"sessionID": "ses_child"},
                "content": [v2_text("<task_result>parent fallback text</task_result>")],
            },
        )
        root = v2_session("coordinator", v2_assistant(task))
        child = v2_session("planner", v2_assistant(v2_text("real child answer")))
        run, to_file = fake_opencode({"ses_root": root, "ses_child": child})
        monkeypatch.setenv("COORDINATOR_SESSION_TITLE", "coordinator-run")
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode", run)
        monkeypatch.setattr(dump_subagent_transcripts, "run_opencode_to_file", to_file)
        assert dump_subagent_transcripts.main() == 0
        captured = capsys.readouterr()
        assert "real child answer" in captured.out
        assert "parent fallback text" not in captured.out


class TestPartialRepair:
    def test_repair_partial_pretty_printed_export(self, tmp_path):
        messages = [v2_assistant(v2_text(f"message {i}")) for i in range(20)]
        export = v2_session("coordinator", *messages)
        raw = json.dumps(export, indent=2)
        total = len(messages)
        for fraction in [0.10, 0.25, 0.50, 0.75, 0.90, 0.99]:
            path = tmp_path / f"partial-{fraction}.json"
            path.write_text(raw[: int(len(raw) * fraction)])
            with pytest.raises(json.JSONDecodeError) as excinfo:
                json.loads(path.read_text())
            repaired, recovered = dump_subagent_transcripts.repair_partial_export(
                str(path), excinfo.value
            )
            assert repaired is not None, fraction
            assert 1 <= recovered <= total
            assert repaired["messages"][0]["content"][0]["text"] == "message 0"

    def test_load_export_partial_note_reports_recovered_messages(self, tmp_path):
        messages = [v2_assistant(v2_text(f"message {i}")) for i in range(5)]
        export = v2_session("coordinator", *messages)
        raw = json.dumps(export, indent=2)
        path = tmp_path / "partial.json"
        path.write_text(raw[: int(len(raw) * 0.5)])
        parsed, _, note = dump_subagent_transcripts.load_export(str(path))
        assert parsed is not None
        assert "recovered_messages=" in note
        recovered = int(re.search(r"recovered_messages=(\d+)", note).group(1))
        assert 1 <= recovered <= len(messages)


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-" + "A" * 20,
        "sk-or-v1-" + "A" * 20,
        "sk-ant-" + "A" * 20,
    ],
)
def test_redacts_openai_style_keys(secret):
    redacted = dump_subagent_transcripts.redact(f"key {secret} end")
    assert secret not in redacted
    assert "[REDACTED]" in redacted
