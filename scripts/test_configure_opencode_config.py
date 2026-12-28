import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).with_name("configure_opencode_config.py")


def load_module():
    spec = importlib.util.spec_from_file_location("configure_opencode_config", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


configure_opencode_config = load_module()


def test_empty_base_sets_random_websearch_provider():
    assert configure_opencode_config.build_config("", "opencode/big-pickle", "", "") == {
        "websearch": {"provider": "random"}
    }


def test_non_openai_model_preserves_provider_and_overrides_websearch():
    base = json.dumps(
        {
            "provider": {"anthropic": {"options": {"timeout": 5}}},
            "websearch": {"provider": "brave", "extra": True},
        }
    )

    assert configure_opencode_config.build_config(
        base, "opencode/big-pickle", "http://proxy", "secret"
    ) == {
        "provider": {"anthropic": {"options": {"timeout": 5}}},
        "websearch": {"provider": "random"},
    }


def test_openai_model_merges_proxy_and_model_into_existing_config():
    base = json.dumps(
        {
            "provider": {
                "openai": {
                    "options": {"baseURL": "https://old", "timeout": 5},
                    "models": {"existing": {"name": "existing"}},
                },
                "anthropic": {"options": {"timeout": 5}},
            },
            "websearch": {"provider": "brave"},
        }
    )

    assert configure_opencode_config.build_config(
        base, "openai/gpt-5.6-luna", "http://proxy", "secret"
    ) == {
        "provider": {
            "openai": {
                "options": {"baseURL": "http://proxy", "apiKey": "secret", "timeout": 5},
                "models": {
                    "existing": {"name": "existing"},
                    "gpt-5.6-luna": {"name": "gpt-5.6-luna"},
                },
            },
            "anthropic": {"options": {"timeout": 5}},
        },
        "websearch": {"provider": "random"},
    }


@pytest.mark.parametrize(
    ("model", "expect_openai"),
    [("opencode/big-pickle", False), ("openai/gpt-5.6-luna", True)],
)
def test_cli_reads_env_and_prints_compact_json(model, expect_openai):
    env = {
        "OPENCODE_CONFIG_CONTENT": json.dumps({"provider": {"anthropic": {}}}),
        "OPENAI_PROXY_URL": "http://proxy",
        "OPENAI_PROXY_CALLER_KEY": "secret",
    }
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--model", model],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    config = json.loads(result.stdout)
    assert result.stdout.strip() == json.dumps(config, separators=(",", ":"))
    assert config["websearch"] == {"provider": "random"}
    assert config["provider"]["anthropic"] == {}
    if expect_openai:
        assert config["provider"]["openai"] == {
            "options": {"baseURL": "http://proxy", "apiKey": "secret"},
            "models": {"gpt-5.6-luna": {"name": "gpt-5.6-luna"}},
        }
    else:
        assert "openai" not in config["provider"]
