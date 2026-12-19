import os
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parents[1]
PICKLE = "opencode/big-pickle"
GO = "opencode-go-openai/qwen3.8-flash"
GPT = "openai/gpt-5.6-luna"
MODELS = f"{PICKLE}\n{GO}\nopenai/gpt-6-luna\n{GPT}"


@pytest.mark.parametrize("workflow", ["opencode", "refine-issues"])
@pytest.mark.parametrize(
    "models,key,expected,source",
    [
        (MODELS, "key", GPT, "preferred OpenAI model"),
        (MODELS, "", GO, "discovery"),
        (f"{PICKLE}\n{GO}\nopenai/gpt-6-luna", "key", GO, "discovery"),
        (f"{GPT}\nother/model", "", "other/model", "fallback: last resort (deny-list filtered)"),
    ],
)
def test_automatic_selection(tmp_path, capfd, workflow, models, key, expected, source):
    assert select(tmp_path, workflow, models, key) == expected
    if workflow == "opencode":
        log = capfd.readouterr().out
        assert f"Chosen model is {expected} (source: {source})" in log
        if expected == GPT:
            assert not (tmp_path / "model-discovery.out").exists()
        else:
            assert "Model detection statuses: opencode=0 tee=0" in log


def test_explicit_model_wins(tmp_path):
    assert select(tmp_path, "opencode", MODELS, "key", PICKLE) == PICKLE
    assert not (tmp_path / "model-discovery.out").exists()


def select(tmp_path, workflow, models, key, requested=""):
    yaml = (ROOT / ".github/workflows" / f"{workflow}.yml").read_text()
    output = tmp_path / "output"
    stub = tmp_path / "opencode"
    stub.write_text(f"#!/bin/sh\necho 'CARRIERS: coordinator: {GO}'\n")
    stub.chmod(0o755)
    (tmp_path / "agent-runner").symlink_to(ROOT)
    if workflow == "opencode":
        step = (
            yaml.split("id: select-model", 1)[1]
            .split("run: |", 1)[1]
            .split("\n      - name:", 1)[0]
        )
        script = dedent(step)
    else:
        step = yaml[
            yaml.index("          available_models_file=") : yaml.index(
                "          refined=0"
            )
        ]
        script = dedent(step) + 'echo "model=$selection_model" > "$GITHUB_OUTPUT"'
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT,
        check=True,
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_ENV": str(tmp_path / "env"),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_TOKEN": "",
            "OPENCODE_AUTH_CONTENT": "",
            "OPENCODE_GO_API_KEY": "go",
            "OPENCODE_GO_2_API_KEY": "",
            "OPENAI_PROXY_URL": "http://localhost",
            "OPENAI_PROXY_CALLER_KEY": key,
            "MODEL_TEXT": requested,
            "AVAILABLE_MODELS": models,
            "PROMPT": "test",
            "DISCOVERY_TIMEOUT": "1",
        },
    )
    return output.read_text().strip().removeprefix("model=")
