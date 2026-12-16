import json
import os
import subprocess
from pathlib import Path


SCRIPT = Path(__file__).with_name("select_model.sh")
WORKFLOWS = [
    Path(__file__).parents[1] / ".github/workflows/hourly-issue.yml",
    Path(__file__).parents[1] / ".github/workflows/refine-issues.yml",
    Path(__file__).parents[1] / ".github/workflows/opencode.yml",
]


def run_selector(models, *, env=None, auth=None, deny_file=None):
    command = [SCRIPT, "/dev/stdin"]
    if deny_file:
        command.append(str(deny_file))
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **(env or {}), **({"OPENCODE_AUTH_FILE": str(auth)} if auth else {})},
    ) as process:
        stdout, stderr = process.communicate("\n".join(models) + "\n")
    return process.returncode, dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line), stderr


def write_auth(tmp_path, value):
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(value))
    return path


def test_ordering_and_deduplication(tmp_path):
    status, output, _ = run_selector(
        ["openrouter/demo:free", "opencode/big-pickle", "opencode/big-pickle"],
        env={"OPENROUTER_API_KEY": "key"},
    )
    assert status == 0
    assert output["model"] == "opencode/big-pickle"


def test_deny_list(tmp_path):
    status, output, _ = run_selector(["opencode/nemotron-3-ultra-free", "opencode/big-pickle"])
    assert status == 0
    assert output["model"] == "opencode/big-pickle"


def test_oauth_validation(tmp_path):
    model = "openai/gpt-5.6-luna"
    valid = write_auth(tmp_path, {"openai": {"type": "oauth", "access": "a", "refresh": "r"}})
    assert run_selector([model], auth=valid)[1]["model"] == model
    invalid = write_auth(tmp_path, {"openai": {"type": "oauth", "access": "a"}})
    assert run_selector([model], auth=invalid)[0] != 0


def test_missing_credentials_and_fallback():
    status, output, _ = run_selector(["openrouter/demo:free", "opencode/big-pickle"])
    assert status == 0
    assert output["model"] == "opencode/big-pickle"
    assert output["source"] == "preferred list"


def test_empty_input_fails():
    assert run_selector([])[0] != 0


def test_last_resort_source_label_for_non_preferred_available_model():
    status, output, _ = run_selector(
        ["openrouter/some-paid-model"],
        env={"OPENROUTER_API_KEY": "key"},
    )
    assert status == 0
    assert output["model"] == "openrouter/some-paid-model"
    assert output["source"] == "last resort (deny-list filtered)"


def test_opencode_colon_free_is_usable_and_preferred():
    status, output, _ = run_selector(["opencode/some-model:free"])
    assert status == 0
    assert output["model"] == "opencode/some-model:free"
    assert output["source"] == "preferred list"


def test_malformed_deny_list_fails_closed(tmp_path):
    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("[ malformed\n")
    status, output, _ = run_selector(
        ["opencode/big-pickle"], deny_file=deny_file
    )
    assert status != 0
    assert output == {}


def test_unreadable_deny_list_fails_closed(tmp_path):
    status, output, _ = run_selector(
        ["opencode/big-pickle"], deny_file=tmp_path / "missing-deny.txt"
    )
    assert status != 0
    assert output == {}


def test_explicit_model_rejects_malformed_deny_list(tmp_path):
    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("[ malformed\n")
    result = subprocess.run(
        [SCRIPT, "--validate-deny-list", str(deny_file)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "invalid or unreadable" in result.stderr


def test_blank_line_deny_list_fails_closed(tmp_path):
    for payload in ["\n", "/nemotron-\n\n", "\n/nemotron-\n", "   \n"]:
        deny_file = tmp_path / "deny.txt"
        deny_file.write_text(payload)
        status, output, stderr = run_selector(
            ["opencode/big-pickle"], deny_file=deny_file
        )
        assert status == 2, payload
        assert output == {}
        assert "invalid or unreadable" in stderr


def test_explicit_model_rejects_blank_line_deny_list(tmp_path):
    for payload in ["\n", "/nemotron-\n\n", "\n/nemotron-\n", "   \n"]:
        deny_file = tmp_path / "deny.txt"
        deny_file.write_text(payload)
        result = subprocess.run(
            [SCRIPT, "--validate-deny-list", str(deny_file)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 2, payload
        assert "invalid or unreadable" in result.stderr


def test_empty_deny_list_is_valid(tmp_path):
    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("")
    result = subprocess.run(
        [SCRIPT, "--validate-deny-list", str(deny_file)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    status, output, _ = run_selector(
        ["opencode/big-pickle"], deny_file=deny_file
    )
    assert status == 0
    assert output["model"] == "opencode/big-pickle"


GO_CASES = [
    ("opencode-go-openai/gpt-5.6-luna", "OPENCODE_GO_API_KEY"),
    ("opencode-go-openai-2/gpt-5.6-luna", "OPENCODE_GO_2_API_KEY"),
    ("opencode-go-anthropic/claude-sonnet-4-5", "OPENCODE_GO_API_KEY"),
    ("opencode-go-anthropic-2/claude-sonnet-4-5", "OPENCODE_GO_2_API_KEY"),
]


def go_env(key):
    return {
        "OPENCODE_GO_API_KEY": "key" if key == "OPENCODE_GO_API_KEY" else "",
        "OPENCODE_GO_2_API_KEY": "key" if key == "OPENCODE_GO_2_API_KEY" else "",
    }


def test_go_providers_usable_as_last_resort():
    for model, key in GO_CASES:
        status, output, _ = run_selector([model], env=go_env(key))
        assert status == 0, model
        assert output["model"] == model
        assert output["source"] == "last resort (deny-list filtered)"


def test_go_providers_require_matching_key():
    for model, key in GO_CASES:
        other = "OPENCODE_GO_2_API_KEY" if key == "OPENCODE_GO_API_KEY" else "OPENCODE_GO_API_KEY"
        assert run_selector([model], env=go_env(other))[0] != 0
        assert run_selector([model], env={"OPENCODE_GO_API_KEY": "", "OPENCODE_GO_2_API_KEY": ""})[0] != 0


def test_go_preferred_qwen_beats_anthropic():
    status, output, _ = run_selector(
        ["opencode-go-anthropic/claude-sonnet-4-5", "opencode-go-openai/qwen3.8-flash"],
        env={"OPENCODE_GO_API_KEY": "key", "OPENCODE_GO_2_API_KEY": ""},
    )
    assert status == 0
    assert output["model"] == "opencode-go-openai/qwen3.8-flash"
    assert output["source"] == "preferred list"


def test_go_deny_list_wins(tmp_path):
    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("claude-sonnet\n")
    status, _, _ = run_selector(
        ["opencode-go-anthropic/claude-sonnet-4-5"],
        env=go_env("OPENCODE_GO_API_KEY"),
        deny_file=deny_file,
    )
    assert status != 0


def test_workflows_invoke_shared_selector_and_preserve_explicit_model():
    for workflow in WORKFLOWS:
        content = workflow.read_text()
        assert "select_model.sh" in content
        assert "OPENCODE_GO_API_KEY: ${{ secrets.OPENCODE_GO_API_KEY }}" in content
        assert "OPENCODE_GO_2_API_KEY: ${{ secrets.OPENCODE_GO_2_API_KEY }}" in content
    opencode = WORKFLOWS[-1].read_text()
    assert 'requested="${MODEL_TEXT:-}"' in opencode
    assert 'select_model.sh" --validate-deny-list "$deny_file"' in opencode
    assert "Failed to validate model deny-list; not dispatching." in opencode
    assert 'if [[ -z "$fallback_model" && -z "${requested:-}" ]]' in opencode
    assert "No coordinator fallback model is available; not dispatching." in opencode
    assert "fallback: last resort (deny-list filtered)" not in opencode
