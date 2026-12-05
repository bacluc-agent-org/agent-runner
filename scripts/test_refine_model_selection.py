import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/refine-issues.yml"


def run_selection(
    models: list[str], *, auth: object | None = None, include_fallback: bool = True, **variables: str
) -> str:
    content = WORKFLOW.read_text()
    start = content.index("          selection_model=''")
    end = content.index("          refined=0", start)
    fragment = content[start:end]
    if not include_fallback:
        fragment = fragment[: fragment.index("          if [[ -z \"$selection_model\" ]]", fragment.index("          for candidate in"))]
    with TemporaryDirectory() as directory:
        home = Path(directory) / "home"
        runner_temp = Path(directory) / "runner-temp"
        if auth is not None:
            auth_path = home / ".local/share/opencode"
            auth_path.mkdir(parents=True)
            (auth_path / "auth.json").write_text(json.dumps(auth))
        setup = (
            'available_models_file="$RUNNER_TEMP/available-models.txt"\n'
            'mkdir -p "$RUNNER_TEMP"\n'
            'printf "%s\\n" "$AVAILABLE_MODELS" > "$available_models_file"\n'
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", setup + fragment + 'printf "%s\\n" "$selection_model"'],
            cwd=ROOT,
            env={
                **os.environ,
                "HOME": str(home),
                "RUNNER_TEMP": str(runner_temp),
                "AVAILABLE_MODELS": "\n".join(models),
                "OPENCODE_GO_API_KEY": variables.get("OPENCODE_GO_API_KEY", ""),
                "OPENCODE_GO_2_API_KEY": variables.get("OPENCODE_GO_2_API_KEY", ""),
                "OPENROUTER_API_KEY": variables.get("OPENROUTER_API_KEY", ""),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.splitlines()[-1]


VALID_AUTH = {"openai": {"type": "oauth", "access": "access", "refresh": "refresh", "expires": 1}}


def test_openai_requires_valid_auth_file():
    model = "openai/gpt-5.6-luna"
    assert run_selection([model], auth=VALID_AUTH, include_fallback=False) == model
    assert run_selection([model], include_fallback=False) == ""
    assert run_selection([model], auth={"openai": {"type": "oauth", "access": "access"}}, include_fallback=False) == ""


def test_deny_list_filters_openai_before_selection_and_fallback():
    denied = "openai/gpt-6-luna"
    allowed = "openai/gpt-5.6-luna"
    assert run_selection([denied, allowed], auth=VALID_AUTH) == allowed
    assert run_selection([denied, "other/provider/model"], auth=VALID_AUTH) == "other/provider/model"


def test_openai_fallback_requires_numeric_expiry():
    model = "openai/gpt-5.6-luna"
    fallback = "other/provider/model"
    missing_expiry = {"openai": {"type": "oauth", "access": "access", "refresh": "refresh"}}
    non_numeric_expiry = {"openai": {**missing_expiry["openai"], "expires": "1"}}
    assert run_selection([model, fallback], auth=missing_expiry) == fallback
    assert run_selection([model, fallback], auth=non_numeric_expiry) == fallback


def test_openrouter_requires_api_key():
    model = "openrouter/example-free"
    assert run_selection([model], OPENROUTER_API_KEY="key", include_fallback=False) == model
    assert run_selection([model], include_fallback=False) == ""


def test_existing_provider_selection_rules_remain_intact():
    assert run_selection(["opencode-go-openai/qwen3.8-flash"], OPENCODE_GO_API_KEY="key") == "opencode-go-openai/qwen3.8-flash"
    assert run_selection(["opencode-go-openai-2/qwen3.8-flash"], OPENCODE_GO_2_API_KEY="key") == "opencode-go-openai-2/qwen3.8-flash"
    assert run_selection(["opencode/big-pickle"]) == "opencode/big-pickle"
    assert run_selection(["opencode/example-free"]) == "opencode/example-free"
