"""Exercise select_luna_worker.py and its wiring in opencode.yml."""

import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent
ROOT = SCRIPTS.parent
WORKFLOW = ROOT / ".github/workflows/opencode.yml"
SCRIPT = SCRIPTS / "select_luna_worker.py"


def run(tmp_path, selected, available, preferred="", extra_args=()):
    available_file = tmp_path / "available.txt"
    available_file.write_text("\n".join(available) + "\n")
    args = [sys.executable, str(SCRIPT), "--selected", selected, "--available", str(available_file)]
    if preferred:
        args += ["--preferred", preferred]
    args += list(extra_args)
    return subprocess.run(args, capture_output=True, text=True)


def test_non_luna_selected_keeps_itself_and_has_no_worker(tmp_path):
    result = run(tmp_path, "opencode/big-pickle", ["opencode/big-pickle"])
    assert result.returncode == 0, result.stderr
    assert result.stdout == "opencode/big-pickle\t\n"


def test_luna_selected_uses_preferred_supervisor(tmp_path):
    result = run(tmp_path, "openai/gpt-6-luna", ["opencode/big-pickle"], "opencode/big-pickle")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "opencode/big-pickle\topenai/gpt-6-luna\n"


def test_luna_preferred_supervisor_is_skipped(tmp_path):
    result = run(
        tmp_path,
        "openai/gpt-6-luna",
        ["opencode/big-pickle", "openai/gpt-5.6-luna"],
        "openai/gpt-6-luna-fast",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "opencode/big-pickle\topenai/gpt-6-luna\n"


def test_shared_deny_listed_preferred_supervisor_is_skipped(tmp_path):
    result = run(tmp_path, "openai/gpt-6-luna", ["openai/gpt-5.6-luna"], "opencode/mimo-v2.6-flash")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "openai/gpt-5.6-luna\topenai/gpt-6-luna\n"


def test_only_luna_available_fails_closed(tmp_path):
    result = run(tmp_path, "openai/gpt-6-luna", ["openai/gpt-6-luna"])
    assert result.returncode == 1
    assert "No supervisor model" in result.stderr
    assert result.stdout == ""


def test_gpt_5_6_luna_is_not_a_worker(tmp_path):
    result = run(tmp_path, "openai/gpt-5.6-luna", ["opencode/big-pickle"])
    assert result.returncode == 0, result.stderr
    assert result.stdout == "openai/gpt-5.6-luna\t\n"

    as_supervisor = run(tmp_path, "openai/gpt-6-luna", ["openai/gpt-5.6-luna"])
    assert as_supervisor.returncode == 0, as_supervisor.stderr
    assert as_supervisor.stdout == "openai/gpt-5.6-luna\topenai/gpt-6-luna\n"


def test_every_gpt_6_luna_variant_is_a_worker(tmp_path):
    for variant in [
        "openai/gpt-6-luna-fast",
        "openai/gpt-6-luna-preview",
        "opencode-go-openai/gpt-6-luna",
        "opencode-go-openai-2/gpt-6-luna",
    ]:
        result = run(tmp_path, variant, ["opencode/big-pickle"])
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"opencode/big-pickle\t{variant}\n", variant


def test_defaults_resolve_to_the_repository_lists(tmp_path):
    result = run(
        tmp_path,
        "openai/gpt-6-luna",
        ["opencode/mimo-v2.6-flash", "opencode/big-pickle"],
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "opencode/big-pickle\topenai/gpt-6-luna\n"


def step_block(name):
    content = WORKFLOW.read_text()
    start = content.index(f"\n      - name: {name}\n")
    try:
        end = content.index("\n      - name: ", start + 1)
    except ValueError:
        end = len(content)
    return content[start:end]


def test_workflow_wires_the_luna_worker():
    content = WORKFLOW.read_text()
    for expected in [
        "id: luna",
        "scripts/luna-worker-agent.md",
        "scripts/top-level-model-deny-list.txt",
        "WORKER_MODEL: ${{ steps.luna.outputs.worker }}",
        "select_luna_worker.py",
    ]:
        assert expected in content, expected

    assert content.count(
        'if grep -Eq "$deny_re" <<<"$model" && ! grep -Eq "$top_deny_re" <<<"$model"; then'
    ) == 1

    for name in ["Ensure progress comment", "Run coordinator", "Post run-result comment"]:
        assert "steps.select-model.outputs.model" not in step_block(name), name
        assert "steps.luna.outputs.model" in step_block(name), name
