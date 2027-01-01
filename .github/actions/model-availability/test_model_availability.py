import json
import os
import re
import subprocess
import textwrap
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import model_availability


CONFIG = {
    "provider": {
        "opencode-go-openai": {"options": {"baseURL": "https://opencode.ai/zen/go/v1"}},
        "opencode-go-anthropic": {"options": {"baseURL": "https://opencode.ai/zen/go/v1/messages"}},
        "openrouter": {"options": {"baseURL": "https://openrouter.ai/api/v1"}},
    }
}

def run_cache_update(
    tmp_path, *, fatal_model, selected_model, provider_wide="false", reason="model_unavailable"
):
    workflow = Path(".github/workflows/opencode.yml").read_text()
    step = workflow.split("- name: Update cache on coordinator failure", 1)[1].split(
        "\n      - name:", 1
    )[0]
    script = textwrap.dedent(re.search(r"\n        run: \|\n((?:          .*\n|\n)+)", step).group(1))
    cache_path = tmp_path / "cache.json"
    cache_path.write_text(
        json.dumps(
            {
                "opencode/crux-alpha-free": {"ok": True, "checked": "old"},
                "opencode/other": {"ok": True, "checked": "old"},
                "openrouter/example": {"ok": True, "checked": "old"},
            }
        )
    )
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "path = os.environ['CACHE_FIXTURE']\n"
        "if sys.argv[1:3] == ['issue', 'view']:\n"
        "    print(open(path).read())\n"
        "elif sys.argv[1:3] == ['issue', 'edit']:\n"
        "    with open(path, 'w') as cache:\n"
        "        cache.write(sys.argv[sys.argv.index('--body') + 1])\n"
    )
    fake_gh.chmod(0o755)
    result = subprocess.run(
        ["bash", "-Eeuo", "pipefail", "-c", script],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CACHE_FIXTURE": str(cache_path),
            "ISSUE_REPOSITORY": "example/cache",
            "SELECTED_MODEL": selected_model,
            "FATAL_MODEL": fatal_model,
            "FATAL_PROVIDER_WIDE": provider_wide,
            "FATAL_REASON": reason,
            "FATAL_PROVIDER": "opencode",
            "CACHE_ISSUE": "1",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(cache_path.read_text())


@pytest.mark.parametrize("fatal_model", ["", "unknown"])
def test_cache_update_falls_back_to_selected_model_when_fatal_model_is_missing(tmp_path, fatal_model):
    cache = run_cache_update(
        tmp_path, fatal_model=fatal_model, selected_model="opencode/crux-alpha-free"
    )

    assert cache["opencode/crux-alpha-free"]["ok"] is False
    assert "unknown" not in cache
    assert cache["opencode/other"] == {"ok": True, "checked": "old"}
    assert cache["openrouter/example"] == {"ok": True, "checked": "old"}


def test_cache_update_prefers_real_fatal_model(tmp_path):
    cache = run_cache_update(
        tmp_path,
        fatal_model="openrouter/failed-model",
        selected_model="opencode/crux-alpha-free",
    )

    assert cache["openrouter/failed-model"]["ok"] is False
    assert cache["opencode/crux-alpha-free"] == {"ok": True, "checked": "old"}


def test_cache_update_keeps_provider_wide_balance_invalidation(tmp_path):
    cache = run_cache_update(
        tmp_path,
        fatal_model="unknown",
        selected_model="opencode/crux-alpha-free",
        provider_wide="true",
        reason="balance",
    )

    assert cache["opencode/crux-alpha-free"]["ok"] is False
    assert cache["opencode/other"]["ok"] is False
    assert cache["openrouter/example"] == {"ok": True, "checked": "old"}


@pytest.fixture(autouse=True)
def _provider_api_keys(monkeypatch):
    """Provider discovery tests exercise the real PROVIDERS loop; provide the keys."""
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "test-go-key")
    monkeypatch.setenv("OPENCODE_GO_2_API_KEY", "test-go-2-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")


@pytest.fixture(autouse=True)
def _reset_discovery_timeout():
    model_availability.DISCOVERY_TIMED_OUT = False
    yield
    model_availability.DISCOVERY_TIMED_OUT = False


@pytest.fixture(autouse=True)
def _sandbox_env(monkeypatch):
    """Agent sandboxes inject OpenAI OAuth proxy proxy and ChatGPT OAuth env that leaks into
    opencode_env() and OAuth discovery; tests that need them set them explicitly."""
    for var in (
        "OPENAI_PROXY_URL",
        "OPENAI_PROXY_CALLER_KEY",
        "OPENAI_ACCESS_TOKEN",
        "OPENAI_ACCESS_TOKEN_FILE",
        "OPENAI_REFRESH_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)


def fake_run(args, *a, **kw):
    if args == ["opencode", "models", "--standalone"]:
        return types.SimpleNamespace(stdout="opencode/a-free\n")
    if args == ["opencode", "debug", "config", "--standalone"]:
        kw["stdout"].write(json.dumps(CONFIG))
        return types.SimpleNamespace(stdout="")
    raise AssertionError(f"unexpected args: {args}")


class TestRunOpencode:
    """Real process-tree regressions: opencode must not leave grandchildren
    alive after timeout or early exit (agent-todo#519)."""

    def test_timeout_terminates_whole_process_group(self, tmp_path):
        marker = tmp_path / "orphan-ran"
        with pytest.raises(subprocess.TimeoutExpired):
            model_availability.run_opencode(
                ["bash", "-c", f"(sleep 2 && touch '{marker}') >/dev/null 2>&1 & sleep 30"],
                timeout=1,
                capture_output=True,
            )
        time.sleep(3)
        assert not marker.exists()

    def test_success_exit_terminates_process_group(self, tmp_path):
        marker = tmp_path / "orphan-ran"
        result = model_availability.run_opencode(
            ["bash", "-c", f"(sleep 2 && touch '{marker}') >/dev/null 2>&1 & exit 0"],
            timeout=30,
            capture_output=True,
        )
        assert result.returncode == 0
        time.sleep(3)
        assert not marker.exists()

    def test_check_true_raises_called_process_error_with_returncode(self):
        with pytest.raises(subprocess.CalledProcessError) as error:
            model_availability.run_opencode(["bash", "-c", "exit 3"], check=True)
        assert error.value.returncode == 3


class TestDiscoverModels:
    def test_provider_config_reads_urls_from_array_shaped_debug_output(self, monkeypatch, tmp_path):
        config_path = tmp_path / "opencode.jsonc"
        config_path.write_text(
            '{\n// provider URL and environment key\n"provider":{"openrouter":{"options":{'
            '"baseURL":"https://openrouter.ai/api/v1","apiKey":"{env:OPENROUTER_API_KEY}",'
            '},},},\n}'
        )
        override_path = tmp_path / "override.jsonc"
        override_path.write_text(
            '{"provider":{"openrouter":{"options":{"apiKey":"{env:OTHER_KEY}"}}}}'
        )

        def fake_run(args, *a, **kw):
            assert args == ["opencode", "debug", "config", "--standalone"]
            kw["stdout"].write(
                json.dumps(
                    [
                        {
                            "type": "document",
                            "path": str(config_path),
                            "info": {"providers": {"openrouter": {"settings": {}}}},
                        },
                        {"type": "document", "path": str(override_path)},
                        {"type": "directory", "path": str(tmp_path)},
                        {"type": "document", "info": {"plugins": []}},
                    ]
                )
            )
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        assert model_availability.load_provider_config() == {
            "openrouter": {
                "baseURL": "https://openrouter.ai/api/v1",
                "apiKey": "{env:OTHER_KEY}",
            }
        }

    def test_discovers_probeable_openai_oauth_models(self, monkeypatch, tmp_path):
        captured = {}
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "test-token")

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"models": [{"slug": "gpt-5.6-luna", "supported_in_api": true}, {"slug": "gpt-5.6-sol", "supported_in_api": false}]}'

        def fake_urlopen(request, timeout=30):
            if request.full_url.startswith("https://chatgpt.com/backend-api/codex/models"):
                captured["url"] = request.full_url
                captured["authorization"] = request.get_header("Authorization")
                captured["originator"] = request.get_header("Originator")
                captured["beta"] = request.get_header("Openai-beta")
            return FakeResponse()

        def fake_run_with_openai_provider(args, *a, **kw):
            if args == ["opencode", "debug", "config", "--standalone"]:
                config = json.loads(json.dumps(CONFIG))
                config["provider"]["openai"] = {"options": {}}
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            return fake_run(args, *a, **kw)

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_with_openai_provider)

        models, _ = model_availability.discover_models()

        assert "openai/gpt-5.6-luna" in models
        assert "openai/gpt-5.6-sol" not in models
        assert model_availability.available_models(
            {"openai/gpt-5.6-luna": {"ok": True, "checked": "2026-09-06T11:00:00Z"}},
            models,
            {},
            datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc),
        ) == ["openai/gpt-5.6-luna"]
        assert captured["url"].startswith("https://chatgpt.com/backend-api/codex/models?")
        assert captured["authorization"] == "Bearer test-token"
        assert captured["originator"] == "opencode"
        assert captured["beta"] == "responses=experimental"

    def test_oauth_probe_uses_loopback_proxy_and_keeps_bearer_out_of_opencode_env(self, monkeypatch):
        monkeypatch.setenv("OPENAI_PROXY_URL", "http://127.0.0.1:3000/v1")
        monkeypatch.setenv("OPENAI_PROXY_CALLER_KEY", "openai-oauth-proxy-caller")
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "upstream-bearer")
        monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "refresh-secret")

        env = model_availability.opencode_env("openai/gpt-6-luna")
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])

        assert config["provider"]["openai"]["options"] == {
            "baseURL": "http://127.0.0.1:3000/v1",
            "apiKey": "openai-oauth-proxy-caller",
        }
        assert "OPENAI_ACCESS_TOKEN" not in env
        assert "OPENAI_REFRESH_TOKEN" not in env

    def test_retries_transient_cli_initialization_failure(self, monkeypatch):
        calls = 0

        def fail_once(args, *a, **kw):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise subprocess.CalledProcessError(
                    1, args, stderr="ServiceUnavailableError: Location plugins did not finish activating"
                )
            return fake_run(args, *a, **kw)

        monkeypatch.setattr(model_availability, "run_opencode", fail_once)
        monkeypatch.setattr(model_availability.time, "sleep", lambda _: None)
        assert model_availability.discover_models()[0] == ["opencode/a-free"]
        assert calls == 3

    def test_discovery_uses_plugin_safe_environment_and_keeps_nonzero_error(self, monkeypatch):
        captured = {}

        def fail(args, *a, **kw):
            captured["args"] = args
            captured["env"] = kw["env"]
            raise subprocess.CalledProcessError(
                17, args, output="", stderr="Location plugins did not finish activating"
            )

        monkeypatch.setattr(model_availability, "run_opencode", fail)
        with pytest.raises(subprocess.CalledProcessError) as error:
            model_availability.discover_models()

        assert error.value.returncode == 17
        assert captured["args"] == ["opencode", "models", "--standalone"]
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'
        assert "OPENCODE_DISABLE_DEFAULT_PLUGINS" not in captured["env"]

    def test_debug_config_preserves_builtin_providers_in_plugin_safe_environment(self, monkeypatch):
        captured = {}

        def fake_config(args, *a, **kw):
            captured["env"] = kw["env"]
            kw["stdout"].write(json.dumps(CONFIG))
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability, "run_opencode", fake_config)
        assert model_availability.load_provider_config() == {
            "opencode-go-openai": {"baseURL": "https://opencode.ai/zen/go/v1", "apiKey": None},
            "opencode-go-anthropic": {
                "baseURL": "https://opencode.ai/zen/go/v1/messages",
                "apiKey": None,
            },
            "openrouter": {"baseURL": "https://openrouter.ai/api/v1", "apiKey": None},
        }
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'
        assert "OPENCODE_DISABLE_DEFAULT_PLUGINS" not in captured["env"]

    def test_discovers_models_per_provider(self, monkeypatch):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        def fake_urlopen(request, timeout=30):
            captured["headers"] = request.headers
            captured["full_url"] = request.full_url
            return FakeResponse()

        def fake_run_env_check(args, *a, **kw):
            captured["env"] = kw["env"]
            return fake_run(args, *a, **kw)

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_env_check)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {
            "opencode-go-openai": ["glm-5.2"],
            "opencode-go-anthropic": ["glm-5.2"],
            "openrouter": [],
        }
        assert captured["headers"]["User-agent"] == "curl/8.5.0"
        assert not any("Python-urllib" in v for v in captured["headers"].values())
        assert any(k.lower() == "x-opencode-session" for k in captured["headers"])
        assert captured["full_url"].endswith("/models")
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'

    def test_endpoint_failure_per_provider(self, monkeypatch):
        def fail(request, timeout=30):
            raise RuntimeError("403 Forbidden")

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", fail)
        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {
            "opencode-go-openai": [],
            "opencode-go-anthropic": [],
            "openrouter": [],
        }

    def test_missing_baseurl_per_provider(self, monkeypatch):
        config = {
            "provider": {
                "opencode-go-openai": {"options": {"baseURL": "https://opencode.ai/zen/go/v1"}},
            }
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        def fake_run_missing(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_missing)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {"opencode-go-openai": ["glm-5.2"]}

    def test_config_read_failure(self, monkeypatch):
        def fail_config(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            raise RuntimeError("opencode failed")

        monkeypatch.setattr(model_availability, "run_opencode", fail_config)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {}

    def test_filters_openrouter_models_by_whitelist(self, monkeypatch):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                if captured["full_url"].startswith("https://openrouter.ai"):
                    return b'{"data": [{"id": "deepseek/deepseek-chat-v3.1"}, {"id": "zai/GLM-4.5"}, {"id": "qwen/qwen3-8b"}, {"id": "anthropic/claude-sonnet-4.5"}, {"id": "cohere/north-mini-code:free"}]}'
                return b'{"data": [{"id": "deepseek/deepseek-chat-v3.1"}]}'

        def fake_urlopen(request, timeout=30):
            captured["full_url"] = request.full_url
            return FakeResponse()

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        free_models, provider_models = model_availability.discover_models()
        assert provider_models["openrouter"] == ["cohere/north-mini-code:free"]
        assert provider_models["opencode-go-openai"] == ["deepseek/deepseek-chat-v3.1"]
        assert ("openrouter", "OPENROUTER_API_KEY") in model_availability.PROVIDERS

    def test_skips_provider_without_env_key(self, monkeypatch):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        free_models, provider_models = model_availability.discover_models()
        assert "openrouter" not in provider_models
        assert "opencode-go-openai" in provider_models

    def test_skips_provider_with_invalid_baseurl(self, monkeypatch):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        config = {
            "provider": {
                "opencode-go-openai": {
                    "options": {
                        "baseURL": "https://opencode.ai/zen/go/v1",
                        "apiKey": "{env:OPENCODE_GO_API_KEY}",
                    }
                },
                "openrouter": {
                    "options": {
                        "baseURL": "/chat/completions",
                        "apiKey": "{env:OPENROUTER_API_KEY}",
                    }
                },
            }
        }

        def fake_run_invalid(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_invalid)
        free_models, provider_models = model_availability.discover_models()
        assert "openrouter" not in provider_models
        assert "opencode-go-openai" in provider_models

    def test_skips_provider_with_non_string_baseurl(self, monkeypatch):
        config = {
            "provider": {
                "openrouter": {
                    "options": {
                        "baseURL": ["https://openrouter.ai/api/v1"],
                        "apiKey": "{env:OPENROUTER_API_KEY}",
                    }
                }
            }
        }

        def fake_run_non_string(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run_non_string)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {}

    def test_skips_whitelisted_models_from_unprobeable_providers(self, monkeypatch):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        config = {
            "provider": {
                "cortecs2": {"options": {"baseURL": "https://api.cortecs.ai/v1"}},
                "vshn-us-ai": {
                    "options": {
                        "baseURL": "{env:VSHN_US_BASE_URL}",
                        "apiKey": "{env:VSHN_US_AI_API_KEY}",
                    }
                },
                "opencode-go-openai": {
                    "options": {
                        "baseURL": "https://opencode.ai/zen/go/v1",
                        "apiKey": "{env:OPENCODE_GO_API_KEY}",
                    }
                },
            }
        }
        models_output = (
            "opencode/a-free\n"
            "cortecs2/glm-5.1\n"
            "vshn-us-ai/subscription.glm-5.2\n"
            "opencode-go-openai/glm-5.2\n"
        )

        def fake_run_filter(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout=models_output)
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_filter)
        free_models, provider_models = model_availability.discover_models()
        assert "cortecs2/glm-5.1" not in free_models
        assert "vshn-us-ai/subscription.glm-5.2" not in free_models
        assert "opencode-go-openai/glm-5.2" in free_models
        assert "opencode/a-free" in free_models

    def test_provider_with_resolved_api_key_is_probeable(self, monkeypatch):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data": [{"id": "glm-5.2"}]}'

        config = {
            "provider": {
                "opencode-go-openai": {
                    "options": {
                        "baseURL": "https://opencode.ai/zen/go/v1",
                        "apiKey": "sk-resolved-key-value",
                    }
                },
                "cortecs2": {"options": {"baseURL": "https://api.cortecs.ai/v1"}},
            }
        }
        models_output = "opencode/a-free\nopencode-go-openai/glm-5.2\ncortecs2/glm-5.1\n"

        def fake_run_resolved(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout=models_output)
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability, "run_opencode", fake_run_resolved)
        free_models, provider_models = model_availability.discover_models()
        assert "opencode-go-openai/glm-5.2" in free_models
        assert "cortecs2/glm-5.1" not in free_models


EXAMPLE_OPENCODE_WHITELIST = [r"(?:-|:)free$", r"big-pickle", r"glm", r"gpt-5\.6-luna", r"qwen", r"kimi"]

class TestProviderProbeable:
    @pytest.mark.parametrize("config", [{"openrouter": []}, {"openrouter": {"baseURL": []}}])
    def test_malformed_provider_config_is_not_probeable(self, config):
        assert not model_availability.provider_probeable("openrouter/foo:free", config, {})

    @pytest.mark.parametrize(
        "provider_config",
        [
            {"provider": {"openrouter": []}},
            {"provider": {"openrouter": {"options": []}}},
        ],
    )
    def test_malformed_discovered_provider_config_is_ignored(self, monkeypatch, provider_config):
        def fake_run(*args, **kwargs):
            kwargs["stdout"].write(json.dumps(provider_config))
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        assert model_availability.load_provider_config() == {}

    def test_resolved_key(self):
        config = {"openrouter": {"baseURL": "https://openrouter.ai/api/v1", "apiKey": "sk-or-xxx"}}
        assert model_availability.provider_probeable("openrouter/foo:free", config, {})

    def test_missing_key(self):
        config = {"cortecs2": {"baseURL": "https://api.cortecs.ai/v1", "apiKey": None}}
        assert not model_availability.provider_probeable("cortecs2/glm-5.1", config, {})

    def test_env_template(self):
        config = {
            "openrouter": {
                "baseURL": "https://openrouter.ai/api/v1",
                "apiKey": "{env:OPENROUTER_API_KEY}",
            }
        }
        assert model_availability.provider_probeable(
            "openrouter/foo:free", config, {"OPENROUTER_API_KEY": "k"}
        )
        assert not model_availability.provider_probeable("openrouter/foo:free", config, {})

    def test_masked_debug_key_uses_known_provider_environment_key(self):
        config = {"openrouter": {"baseURL": "https://openrouter.ai/api/v1", "apiKey": "***"}}
        assert model_availability.provider_probeable(
            "openrouter/foo:free", config, {"OPENROUTER_API_KEY": "test-key"}
        )

    def test_unknown_provider_passes(self):
        assert model_availability.provider_probeable("opencode/a-free", {}, {})

    def test_invalid_baseurl(self):
        config = {"openrouter": {"baseURL": "/chat/completions", "apiKey": "sk-or-xxx"}}
        assert not model_availability.provider_probeable("openrouter/foo:free", config, {})

    def test_openai_passes_like_builtin_provider(self):
        assert model_availability.provider_probeable("openai/gpt-5.6-luna", {}, {})

class TestParseWhitelistedModels:
    def test_uses_exact_openai_patterns_without_changing_opencode_matching(self):
        output = (
            "openai/gpt-5.6-luna\n"
            "openai/gpt-5.3-codex-spark\n"
            "openai/gpt-5.6-luna-preview\n"
            "openai/gpt-5.3-codex-sparky\n"
            "openai/gpt-5.6-sol\n"
            "openai/gpt-5.6-sol-fast\n"
            "openai/gpt-5.6-terra\n"
            "openai/gpt-5.6-terra-fast\n"
            "openai/gpt-6-astra\n"
            "openai/gpt-6\n"
            "openai/gpt-6-astra-fast\n"
            "openai/gpt-6-luna\n"
            "openai/gpt-6-luna-fast\n"
            "openai/gpt-6-luna-preview\n"
            "opencode/gpt-5.6-luna-preview\n"
            "opencode/ling-3.0-flash-fin-free\n"
        )
        assert model_availability.parse_whitelisted_models(output) == [
            "opencode/ling-3.0-flash-fin-free",
            "openai/gpt-5.3-codex-spark",
            "openai/gpt-5.3-codex-sparky",
            "openai/gpt-5.6-luna",
            "openai/gpt-5.6-luna-preview",
            "openai/gpt-6-luna",
            "openai/gpt-6-luna-fast",
            "openai/gpt-6-luna-preview",
            "opencode/gpt-5.6-luna-preview",
        ]

    def test_extracts_free_models(self):
        output = (
            "opencode/big-pickle\n"
            "opencode/ling-3.0-flash-fin-free\n"
            "opencode/mimo-v2.5-free\n"
            "custom-provider/other-free\n"
            "custom-provider/big-pickle\n"
            "standalone-free\n"
            "big-pickle\n"
            "opencode/paid-model\n"
            "other/paid-model\n"
            "opencode-go-openai/glm-5.3\n"
            "opencode-go-openai/qwen3.8-flash\n"
            "opencode-go-openai/kimi-k3\n"
            "opencode-go-openai/gpt-5.6-luna\n"
            "openrouter/zai/GLM-4.5\n"
            "openrouter/deepseek/deepseek-chat-v3.1\n"
            "openrouter/anthropic/claude-sonnet-4.5\n"
            "openrouter/cohere/north-mini-code:free\n"
            "openrouter/google/gemma-4-31b-it:free\n"
        )
        assert model_availability.parse_whitelisted_models(output) == [
            "big-pickle",
            "custom-provider/big-pickle",
            "custom-provider/other-free",
            "opencode/big-pickle",
            "opencode/ling-3.0-flash-fin-free",
            "opencode/mimo-v2.5-free",
            "openrouter/cohere/north-mini-code:free",
            "openrouter/google/gemma-4-31b-it:free",
            "standalone-free",
            "opencode-go-openai/glm-5.3",
            "opencode-go-openai/gpt-5.6-luna",
            "opencode-go-openai/kimi-k3",
            "opencode-go-openai/qwen3.8-flash",
            "other/paid-model",
        ]

    def test_deduplicates(self):
        assert model_availability.parse_whitelisted_models(
            "opencode/a-free\nopencode/a-free\n",
        ) == ["opencode/a-free"]

    def test_free_first_then_whitelisted(self):
        assert model_availability.parse_whitelisted_models(
            "opencode/glm-5.3\nopencode/z-free\n",
        ) == ["opencode/z-free", "opencode/glm-5.3"]

    def test_case_insensitive_matching(self):
        assert model_availability.parse_whitelisted_models(
            "openrouter/cohere/north-mini-code:free\n",
        ) == ["openrouter/cohere/north-mini-code:free"]


class TestIsWhitelisted:
    def test_matches_case_insensitively(self):
        assert model_availability.is_whitelisted("zai/GLM-4.5", ["glm"])
        assert model_availability.is_whitelisted("qwen/qwen3-8b", ["qwen"])

    def test_no_match(self):
        patterns = EXAMPLE_OPENCODE_WHITELIST
        assert not model_availability.is_whitelisted("deepseek/deepseek-chat-v3.1", patterns)
        assert not model_availability.is_whitelisted("anthropic/claude-sonnet-4.5", patterns)

    def test_free_pattern_is_anchored(self):
        assert model_availability.is_whitelisted("a-free", ["(?:-|:)free$"])
        assert model_availability.is_whitelisted("a:free", ["(?:-|:)free$"])
        assert not model_availability.is_whitelisted("free", ["(?:-|:)free$"])

    def test_empty_patterns_match_nothing(self):
        assert not model_availability.is_whitelisted("anything", [])

    def test_workflow_referenced_models_match(self):
        patterns = EXAMPLE_OPENCODE_WHITELIST
        for model in [
            "opencode/big-pickle",
            "opencode-go-openai/qwen3.8-flash",
            "opencode-go-openai/glm-5.3",
            "opencode-go-openai/kimi-k3",
            "opencode-go-openai/gpt-5.6-luna",
        ]:
            assert model_availability.is_whitelisted(model, patterns)
        assert not model_availability.is_whitelisted("deepseek/deepseek-chat-v3.1", patterns)
        assert not model_availability.is_whitelisted("anthropic/claude-sonnet-4.5", patterns)

    def test_openrouter_free_models_match(self):
        patterns = model_availability.PROVIDER_WHITELISTS["openrouter"]
        for model in [
            "cohere/north-mini-code:free",
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-lightning:free",
            "thinkingmachines/inkling:free",
        ]:
            assert model_availability.is_whitelisted(model, patterns)
        assert not model_availability.is_whitelisted("deepseek/deepseek-chat-v3.1", patterns)
        assert not model_availability.is_whitelisted("anthropic/claude-sonnet-4.5", patterns)


class TestParseGoModelIds:
    def test_extracts_and_deduplicates_ids(self):
        data = json.dumps(
            {"data": [{"id": "glm-5.2"}, {"id": "qwen3.8-flash"}, {"id": "glm-5.2"}]}
        )
        assert model_availability.parse_go_model_ids(data) == ["glm-5.2", "qwen3.8-flash"]

    def test_invalid_json_returns_empty(self):
        assert model_availability.parse_go_model_ids("not json") == []


class TestBuildCandidates:
    def test_skips_providers_without_api_key(self):
        env = {"OPENCODE_GO_API_KEY": "key1"}
        assert model_availability.build_candidates(
            ["opencode/a-free"],
            {"opencode-go-openai": ["glm-5.2"], "opencode-go-anthropic": ["glm-5.2"]},
            env,
        ) == [
            "opencode-go-openai/glm-5.2",
            "opencode-go-anthropic/glm-5.2",
            "opencode/a-free",
        ]

    def test_free_models_last(self):
        env = {"OPENCODE_GO_API_KEY": "key1", "OPENCODE_GO_2_API_KEY": "key2"}
        candidates = model_availability.build_candidates(
            ["opencode/a-free"],
            {
                "opencode-go-openai": ["glm-5.2"],
                "opencode-go-openai-2": ["glm-5.2"],
                "opencode-go-anthropic": ["glm-5.2"],
                "opencode-go-anthropic-2": ["glm-5.2"],
            },
            env,
        )
        assert candidates[-1] == "opencode/a-free"
        assert len(candidates) == 5

    def test_provider_models_are_not_crossed(self):
        env = {"OPENCODE_GO_API_KEY": "key1", "OPENCODE_GO_2_API_KEY": "key2"}
        provider_models = {
            "opencode-go-openai": ["x"],
            "opencode-go-openai-2": ["y"],
        }
        assert model_availability.build_candidates([], provider_models, env) == [
            "opencode-go-openai/x",
            "opencode-go-openai-2/y",
        ]

    def test_deduplicates_overlapping_models(self):
        env = {"OPENCODE_GO_API_KEY": "key1"}
        assert model_availability.build_candidates(
            ["opencode-go-openai/glm-5.2", "opencode/a-free"],
            {"opencode-go-openai": ["glm-5.2"]},
            env,
        ) == ["opencode-go-openai/glm-5.2", "opencode/a-free"]


class TestIsCacheFresh:
    def test_fresh_available(self):
        now = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)
        entry = {"ok": True, "checked": "2026-09-06T10:00:00Z"}
        assert model_availability.is_cache_fresh(entry, now)

    def test_expired_available(self):
        now = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)
        entry = {"ok": True, "checked": "2026-09-06T10:00:00Z"}
        assert not model_availability.is_cache_fresh(entry, now)

    def test_fresh_failed(self):
        now = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)
        entry = {"ok": False, "checked": "2026-09-06T11:30:00Z"}
        assert model_availability.is_cache_fresh(entry, now)

    def test_expired_failed(self):
        now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
        entry = {"ok": False, "checked": "2026-09-05T11:00:00Z"}  # 28h gap > 24h TTL
        assert not model_availability.is_cache_fresh(entry, now)

    def test_exactly_ttl_is_not_fresh(self):
        now = datetime(2026, 9, 7, 10, 0, tzinfo=timezone.utc)
        entry = {"ok": True, "checked": "2026-09-06T10:00:00Z"}  # exactly 24h: 86400 < 86400 is False
        assert not model_availability.is_cache_fresh(entry, now)

    def test_missing_or_malformed_entry(self):
        now = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)
        assert not model_availability.is_cache_fresh(None, now)
        assert not model_availability.is_cache_fresh({"ok": "yes"}, now)
        assert not model_availability.is_cache_fresh({"ok": True}, now)

    def test_failed_ttl_is_one_hour(self):
        # bacluc-agent/agent-todo#311: re-probe failures within the hour so a
        # wrongly-marked model recovers in half the time.
        assert model_availability.FAILED_TTL_HOURS == 1


class TestCandidatePriority:
    def test_big_pickle_first(self):
        assert model_availability.candidate_priority("opencode/big-pickle") == 0
        assert model_availability.candidate_priority("big-pickle") == 0

    def test_qwen_flash_second(self):
        assert model_availability.candidate_priority("opencode-go-openai/qwen3.8-flash") == 1
        assert model_availability.candidate_priority("opencode-go-openai-2/qwen3.8-flash") == 1

    def test_opencode_free_before_openrouter_free(self):
        assert model_availability.candidate_priority("opencode/a-free") == 2
        assert model_availability.candidate_priority("openrouter/zai/GLM-4.5:free") == 3

    def test_opencode_paid(self):
        assert model_availability.candidate_priority("opencode/paid-model") == 4

    def test_openai_models(self):
        assert model_availability.candidate_priority("openai/gpt-5.6-luna") == 1
        assert model_availability.candidate_priority("openai/gpt-6-luna") == 1
        assert model_availability.candidate_priority("openai/gpt-5.4") == 1

    def test_go_openai_providers(self):
        assert model_availability.candidate_priority("opencode-go-openai/glm-5.3") == 5
        assert model_availability.candidate_priority("opencode-go-openai-2/glm-5.3") == 5

    def test_go_openai_gpt_priority(self):
        assert model_availability.candidate_priority("opencode-go-openai/gpt-4") == 2
        assert model_availability.candidate_priority("opencode-go-openai-2/gpt-4") == 2
        assert model_availability.candidate_priority("opencode-go-openai/GPT-4") == 2
        assert model_availability.candidate_priority("opencode-go-openai/gpt-5.6-luna") == 2
        assert model_availability.candidate_priority("opencode-go-openai-2/gpt-4o") == 2

    def test_openrouter_gpt_priority(self):
        assert model_availability.candidate_priority("openrouter/openai/gpt-4o") == 6

    def test_go_openai_non_gpt_priority(self):
        assert model_availability.candidate_priority("opencode-go-openai/glm-5.3") == 5
        assert model_availability.candidate_priority("opencode-go-openai-2/glm-5.3") == 5

    def test_openai_non_gpt_priority(self):
        assert model_availability.candidate_priority("openai/other-model") == 1

    def test_go_anthropic_providers(self):
        assert model_availability.candidate_priority("opencode-go-anthropic/glm-5.3") == 6
        assert model_availability.candidate_priority("opencode-go-anthropic-2/glm-5.3") == 6

    def test_openrouter_paid_and_custom_provider_last(self):
        assert model_availability.candidate_priority("openrouter/anthropic/claude-sonnet-4.5") == 7
        assert model_availability.candidate_priority("custom-provider/other-free") == 7


class TestPrioritizeCandidates:
    def test_sorts_by_priority(self):
        candidates = [
            "openrouter/anthropic/claude-sonnet-4.5",
            "opencode-go-openai/qwen3.8-flash",
            "openai/gpt-6-luna",
            "opencode/a-free",
            "opencode/big-pickle",
        ]
        assert model_availability.prioritize_candidates(candidates) == [
            "opencode/big-pickle",
            "opencode-go-openai/qwen3.8-flash",
            "openai/gpt-6-luna",
            "opencode/a-free",
            "openrouter/anthropic/claude-sonnet-4.5",
        ]

    def test_stable_within_same_priority(self):
        candidates = ["opencode-go-openai/glm-5.3", "opencode-go-openai-2/kimi-k3"]
        assert model_availability.prioritize_candidates(candidates) == candidates


class TestSelectPending:
    def test_stale_highest_priority_first(self):
        now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
        cache = {
            "opencode/big-pickle": {"ok": False, "checked": "2026-09-05T11:00:00Z"},
            "opencode/a-free": {"ok": False, "checked": "2026-09-05T11:00:00Z"},
            "openrouter/anthropic/claude-sonnet-4.5": {"ok": False, "checked": "2026-09-05T11:00:00Z"},
        }
        pending, skipped = model_availability.select_pending(
            list(cache), cache, now
        )
        assert pending == [
            "opencode/big-pickle",
            "opencode/a-free",
            "openrouter/anthropic/claude-sonnet-4.5",
        ]
        assert skipped == 0

    def test_skips_fresh_entries(self):
        now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
        cache = {
            "opencode/big-pickle": {"ok": True, "checked": "2026-09-06T10:00:00Z"},
            "opencode/a-free": {"ok": False, "checked": "2026-09-05T11:00:00Z"},
        }
        pending, skipped = model_availability.select_pending(list(cache), cache, now)
        assert pending == ["opencode/a-free"]
        assert skipped == 0

    def test_all_fresh_returns_no_pending(self):
        now = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)
        cache = {
            "opencode/big-pickle": {"ok": True, "checked": "2026-09-06T10:00:00Z"},
            "opencode/a-free": {"ok": False, "checked": "2026-09-06T11:30:00Z"},
        }
        pending, skipped = model_availability.select_pending(list(cache), cache, now)
        assert pending == []
        assert skipped == 0

    def test_missing_from_cache_is_pending(self):
        now = datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc)
        cache = {"opencode/big-pickle": {"ok": True, "checked": "2026-09-06T10:00:00Z"}}
        pending, skipped = model_availability.select_pending(
            ["opencode/big-pickle", "opencode/a-free"], cache, now
        )
        assert pending == ["opencode/a-free"]
        assert skipped == 0

    def test_caps_at_probe_budget(self):
        now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
        stale = {
            f"opencode-go-openai/model-{i}": {"ok": False, "checked": "2026-09-05T11:00:00Z"}
            for i in range(model_availability.PROBE_BUDGET + 10)
        }
        pending, skipped = model_availability.select_pending(list(stale), stale, now)
        assert len(pending) == model_availability.PROBE_BUDGET
        assert skipped == 10


class TestProbeBudgetCoversCritical:
    def test_budget_covers_workflow_critical_models(self):
        assert model_availability.PROBE_BUDGET >= 28


class TestMergeResults:
    def test_merges_and_overwrites(self):
        cache = {"opencode/a-free": {"ok": True, "checked": "old"}}
        results = {"opencode/a-free": False, "opencode-go-openai/glm-5.2": True}
        assert model_availability.merge_results(cache, results, "2026-09-06T12:00:00Z") == {
            "opencode/a-free": {"ok": False, "checked": "2026-09-06T12:00:00Z"},
            "opencode-go-openai/glm-5.2": {"ok": True, "checked": "2026-09-06T12:00:00Z"},
        }

    def test_go_usage_limit_marks_only_exact_provider_unavailable(self, tmp_path, monkeypatch):
        class Limited:
            returncode = 1
            stdout = "GoUsageLimit"
            stderr = ""

        monkeypatch.setattr(
            model_availability, "run_opencode", lambda *args, **kwargs: Limited()
        )
        results = model_availability.probe_candidates(
            ["opencode-go-openai/model-a"], str(tmp_path)
        )
        cache = {
            "opencode-go-openai/model-a": {"ok": True, "checked": "old"},
            "opencode-go-openai/model-b": {"ok": True, "checked": "old"},
            "opencode-go-openai-2/model-c": {"ok": True, "checked": "old"},
            "openai/model-d": {"ok": True, "checked": "old"},
        }

        assert model_availability.merge_results(cache, results, "now") == {
            "opencode-go-openai/model-a": {"ok": False, "checked": "now"},
            "opencode-go-openai/model-b": {"ok": False, "checked": "now"},
            "opencode-go-openai-2/model-c": {"ok": True, "checked": "old"},
            "openai/model-d": {"ok": True, "checked": "old"},
        }

    def test_go_usage_limit_marks_any_provider_prefix_unavailable(self, tmp_path, monkeypatch):
        class Limited:
            returncode = 1
            stdout = "gOuSaGeLiMiT"
            stderr = ""

        monkeypatch.setattr(
            model_availability, "run_opencode", lambda *args, **kwargs: Limited()
        )
        results = model_availability.probe_candidates(["custom-provider/model-a"], str(tmp_path))
        cache = {
            "custom-provider/model-a": {"ok": True, "checked": "old"},
            "custom-provider/model-b": {"ok": True, "checked": "old"},
            "custom-provider-extra/model-c": {"ok": True, "checked": "old"},
        }

        assert model_availability.merge_results(cache, results, "now") == {
            "custom-provider/model-a": {"ok": False, "checked": "now"},
            "custom-provider/model-b": {"ok": False, "checked": "now"},
            "custom-provider-extra/model-c": {"ok": True, "checked": "old"},
        }

    def test_go_usage_limit_wins_over_same_provider_success(self):
        cache = {
            "custom-provider/model-a": {"ok": True, "checked": "old"},
            "custom-provider/model-b": {"ok": True, "checked": "old"},
            "custom-provider-extra/model-c": {"ok": True, "checked": "old"},
        }
        results = {
            "custom-provider/model-a": False,
            "@provider-wide:custom-provider": False,
            "custom-provider/model-b": True,
        }

        assert model_availability.merge_results(cache, results, "now") == {
            "custom-provider/model-a": {"ok": False, "checked": "now"},
            "custom-provider/model-b": {"ok": False, "checked": "now"},
            "custom-provider-extra/model-c": {"ok": True, "checked": "old"},
        }

    def test_selected_go_usage_limit_provider_is_exact(self, tmp_path):
        log_dir = tmp_path / "model-probes"
        log_dir.mkdir()
        (log_dir / "probe-opencode-go-openai-model-a.log").write_text("GoUsageLimit")

        assert (
            model_availability.go_usage_limit_provider(
                "opencode-go-openai/model-a", str(tmp_path)
            )
            == "opencode-go-openai"
        )
        (log_dir / "probe-other-provider-model-a.log").write_text(
            "gOuSaGeLiMiT"
        )
        assert (
            model_availability.go_usage_limit_provider(
                "other-provider/model-a", str(tmp_path)
            )
            == "other-provider"
        )

    def test_selected_go_usage_limit_reads_fatal_metadata_without_provider(self, tmp_path):
        (tmp_path / "opencode-fatal.json").write_text(
            '{"reason":"balance","model":"unknown","message":"OpenCode Go weekly usage limit reached"}'
        )

        assert (
            model_availability.go_usage_limit_provider(
                "opencode-go-openai/model-a", str(tmp_path)
            )
            == "opencode-go-openai"
        )

    def test_ordinary_failure_remains_model_specific(self, tmp_path, monkeypatch):
        class Failure:
            returncode = 1
            stdout = "model unavailable"
            stderr = ""

        monkeypatch.setattr(
            model_availability, "run_opencode", lambda *args, **kwargs: Failure()
        )
        results = model_availability.probe_candidates(
            ["opencode-go-openai/model-a"], str(tmp_path)
        )
        cache = {
            "opencode-go-openai/model-a": {"ok": True, "checked": "old"},
            "opencode-go-openai/model-b": {"ok": True, "checked": "old"},
        }

        assert model_availability.merge_results(cache, results, "now") == {
            "opencode-go-openai/model-a": {"ok": False, "checked": "now"},
            "opencode-go-openai/model-b": {"ok": True, "checked": "old"},
        }


class TestAvailableModels:
    def test_stale_positive_is_not_available(self):
        now = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)
        cache = {
            "opencode/a-free": {"ok": True, "checked": "2026-09-06T10:00:00Z"},
            "opencode/b-free": {"ok": True, "checked": "2026-09-07T11:00:00Z"},
        }
        assert model_availability.available_models(
            cache, ["opencode/a-free", "opencode/b-free"], {}, now
        ) == ["opencode/b-free"]

    def test_free_first_then_paid(self):
        cache = {
            "opencode-go-openai/glm-5.2": {"ok": True, "checked": "2026-09-06T11:00:00Z"},
            "opencode/a-free": {"ok": True, "checked": "2026-09-06T11:00:00Z"},
            "opencode/b-free": {"ok": False, "checked": "2026-09-06T11:00:00Z"},
            "opencode-go-openai-2/glm-5.2": {"ok": True, "checked": "2026-09-06T11:00:00Z"},
        }
        assert model_availability.available_models(
            cache,
            ["opencode/a-free", "opencode/b-free"],
            {"opencode-go-openai": ["glm-5.2"], "opencode-go-openai-2": ["glm-5.2"]},
            datetime(2026, 9, 6, 12, 0, tzinfo=timezone.utc),
        ) == [
            "opencode/a-free",
            "opencode-go-openai/glm-5.2",
            "opencode-go-openai-2/glm-5.2",
        ]


class TestResolveCacheIssue:
    def test_env_var_wins(self, monkeypatch):
        monkeypatch.setenv("MODEL_AVAILABILITY_CACHE_ISSUE", "7")
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        calls = []

        def fake_run_gh(*args):
            calls.append(args)

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        assert model_availability.resolve_cache_issue() == "7"
        assert calls == []

    def test_auto_detect_by_title(self, monkeypatch):
        monkeypatch.delenv("MODEL_AVAILABILITY_CACHE_ISSUE", raising=False)
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        calls = []

        def fake_run_gh(*args):
            calls.append(args)
            return "3\n"

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        assert model_availability.resolve_cache_issue() == "3"
        assert calls == [
            (
                "api",
                "search/issues?q=repo:bacluc-agent/agent-todo+is:issue+in:title+%22model-discovery+cache%22",
                "--jq",
                ".items[0].number // empty",
            )
        ]

    def test_auto_detect_when_env_empty_string(self, monkeypatch):
        monkeypatch.setenv("MODEL_AVAILABILITY_CACHE_ISSUE", "")
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        calls = []

        def fake_run_gh(*args):
            calls.append(args)
            return "3\n"

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        assert model_availability.resolve_cache_issue() == "3"
        assert calls == [
            (
                "api",
                "search/issues?q=repo:bacluc-agent/agent-todo+is:issue+in:title+%22model-discovery+cache%22",
                "--jq",
                ".items[0].number // empty",
            )
        ]

    def test_no_repo_returns_none(self, monkeypatch, capsys):
        monkeypatch.delenv("MODEL_AVAILABILITY_CACHE_ISSUE", raising=False)
        monkeypatch.delenv("ISSUE_REPOSITORY", raising=False)
        assert model_availability.resolve_cache_issue() is None
        assert "warning: ISSUE_REPOSITORY not set" in capsys.readouterr().err

    def test_search_failure_returns_none(self, monkeypatch, capsys):
        monkeypatch.delenv("MODEL_AVAILABILITY_CACHE_ISSUE", raising=False)
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")

        def fail(*args):
            raise RuntimeError("gh failed")

        monkeypatch.setattr(model_availability, "run_gh", fail)
        assert model_availability.resolve_cache_issue() is None
        assert "warning: failed to auto-detect the cache issue" in capsys.readouterr().err


class TestReadCache:
    def test_reads_issue_body(self, monkeypatch):
        monkeypatch.setattr(
            model_availability,
            "run_gh",
            lambda *args: '{"opencode/a-free": {"ok": true, "checked": "x"}}',
        )
        assert model_availability.read_cache("49") == {
            "opencode/a-free": {"ok": True, "checked": "x"}
        }

    def test_returns_empty_on_failure(self, monkeypatch):
        def fail(*args):
            raise RuntimeError("gh failed")

        monkeypatch.setattr(model_availability, "run_gh", fail)
        assert model_availability.read_cache("49") == {}


class TestWriteCache:
    def test_writes_issue_body(self, monkeypatch):
        monkeypatch.delenv("ISSUE_REPOSITORY", raising=False)
        calls = []

        def fake_run_gh(*args):
            calls.append(args)

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        model_availability.write_cache("49", {"a": 1})
        assert calls == [("issue", "edit", "49", "--body", '{"a": 1}')]

    def test_warns_on_failure(self, monkeypatch, capsys):
        def fail(*args):
            raise RuntimeError("gh failed")

        monkeypatch.setattr(model_availability, "run_gh", fail)
        model_availability.write_cache("49", {"a": 1})
        assert "warning: failed to write cache issue 49" in capsys.readouterr().err

    def test_warns_when_body_exceeds_limit(self, monkeypatch, capsys):
        calls = []

        def fake_run_gh(*args):
            calls.append(args)

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        model_availability.write_cache("49", {"x": "a" * 70000})
        assert calls == []
        err = capsys.readouterr().err
        assert "warning: cache body is" in err
        assert str(model_availability.GITHUB_ISSUE_BODY_LIMIT) in err

    def test_warns_with_gh_stderr(self, monkeypatch, capsys):
        def fail(*args):
            raise subprocess.CalledProcessError(1, args, "", "gh: not authenticated (add-mask)")

        monkeypatch.setattr(model_availability, "run_gh", fail)
        model_availability.write_cache("49", {"a": 1})
        assert "gh: not authenticated (add-mask)" in capsys.readouterr().err


class TestModelsEndpointFor:
    def test_openai_style(self):
        assert (
            model_availability.models_endpoint_for("https://opencode.ai/zen/go/v1")
            == "https://opencode.ai/zen/go/v1/models"
        )

    def test_anthropic_style(self):
        assert (
            model_availability.models_endpoint_for("https://opencode.ai/zen/go/v1/messages")
            == "https://opencode.ai/zen/go/v1/models"
        )

    def test_trailing_slash(self):
        assert (
            model_availability.models_endpoint_for("https://opencode.ai/zen/go/v1/")
            == "https://opencode.ai/zen/go/v1/models"
        )
        assert (
            model_availability.models_endpoint_for("https://opencode.ai/zen/go/v1/messages/")
            == "https://opencode.ai/zen/go/v1/models"
        )


class TestLoadProviderBaseUrls:
    def test_returns_base_urls(self, monkeypatch):
        config = {
            "provider": {
                "opencode-go-openai": {"options": {"baseURL": "https://opencode.ai/zen/go/v1"}},
                "opencode-go-anthropic": {"options": {"baseURL": "https://opencode.ai/zen/go/v1/messages"}},
                "no-base-url": {"options": {}},
            }
        }
        def fake_run(*args, **kwargs):
            kwargs["stdout"].write(json.dumps(config))
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        assert model_availability.load_provider_base_urls() == {
            "opencode-go-openai": "https://opencode.ai/zen/go/v1",
            "opencode-go-anthropic": "https://opencode.ai/zen/go/v1/messages",
        }

    def test_returns_empty_on_failure(self, monkeypatch):
        def fail(*args, **kwargs):
            raise RuntimeError("opencode failed")

        monkeypatch.setattr(model_availability, "run_opencode", fail)
        assert model_availability.load_provider_base_urls() == {}


class TestProbeModelLogging:
    def test_probe_uses_plugin_safe_environment(self, tmp_path, monkeypatch):
        captured = {}

        class FakeResult:
            returncode = 0
            stdout = "OK\n"
            stderr = ""

        def fake_run(*args, **kwargs):
            captured["args"] = args[0]
            captured["env"] = kwargs["env"]
            return FakeResult()

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        assert model_availability.probe_model("opencode/a-free", str(tmp_path))
        assert "--standalone" in captured["args"]
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'

    def test_failed_openai_probe_logs_diagnostics_without_secrets(self, tmp_path, monkeypatch, capsys):
        probe_dir = tmp_path / "model-probes"
        probe_dir.mkdir()
        (probe_dir / "probe-openai-gpt-6-luna.log").write_text(
            "ECONNRESET token caller-key"
        )
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "token")
        monkeypatch.setenv("OPENAI_PROXY_CALLER_KEY", "caller-key")

        model_availability.log_failed_openai_probes(
            {"openai/gpt-6-luna": False, "opencode/a-free": False}, str(tmp_path)
        )

        diagnostic = capsys.readouterr().err
        assert "ECONNRESET" in diagnostic
        assert "[REDACTED]" in diagnostic
        assert "token" not in diagnostic
        assert "caller-key" not in diagnostic

    def test_oauth_probe_registers_the_catalog_model_in_opencode_config(self, tmp_path, monkeypatch):
        captured = {}

        class FakeResult:
            returncode = 0
            stdout = "OK\n"
            stderr = ""

        def fake_run(*args, **kwargs):
            captured["args"] = args[0]
            captured["env"] = kwargs["env"]
            return FakeResult()

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        assert model_availability.probe_model("openai/gpt-6-luna", str(tmp_path))
        assert captured["args"] == [
            "opencode",
            "run",
            "--standalone",
            "--model",
            "openai/gpt-6-luna",
            model_availability.PROBE_PROMPT,
        ]
        config = json.loads(captured["env"]["OPENCODE_CONFIG_CONTENT"])
        assert config["provider"]["openai"]["models"]["gpt-6-luna"] == {
            "name": "gpt-6-luna"
        }

    def test_writes_probe_log_with_stdout_and_stderr(self, tmp_path, monkeypatch):
        class FakeResult:
            returncode = 0
            stdout = "OK\n"
            stderr = "debug: loaded model\n"

        monkeypatch.setattr(
            model_availability, "run_opencode", lambda *args, **kwargs: FakeResult()
        )
        assert (
            model_availability.probe_model("opencode-go-openai/glm-5.2", str(tmp_path))
            is True
        )
        log = tmp_path / "model-probes" / "probe-opencode-go-openai-glm-5.2.log"
        assert log.read_text() == "OK\ndebug: loaded model\n"

    def test_writes_probe_log_even_when_probe_fails(self, tmp_path, monkeypatch):
        class FakeResult:
            returncode = 1
            stdout = "model unavailable\n"
            stderr = ""

        monkeypatch.setattr(
            model_availability, "run_opencode", lambda *args, **kwargs: FakeResult()
        )
        assert model_availability.probe_model("opencode/a-free", str(tmp_path)) is False
        log = tmp_path / "model-probes" / "probe-opencode-a-free.log"
        assert log.read_text() == "model unavailable\n"

    def test_writes_timeout_marker(self, tmp_path, monkeypatch):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=30)

        monkeypatch.setattr(model_availability, "run_opencode", timeout)
        assert model_availability.probe_model("opencode/a-free", str(tmp_path)) is False
        log = tmp_path / "model-probes" / "probe-opencode-a-free.log"
        assert log.read_text() == "TIMEOUT after 30s\n"


class TestDiscoverModelsLogging:
    def test_writes_opencode_models_log(self, tmp_path, monkeypatch):
        class FakeResult:
            stdout = "opencode/a-free\nopencode/big-pickle\n"
            stderr = ""

        class FakeResponse:
            def read(self):
                return b'{"data": []}'

        def fake_run_logging(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout=FakeResult.stdout, stderr=FakeResult.stderr)
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(CONFIG))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run_logging)
        monkeypatch.setattr(
            model_availability.urllib.request,
            "urlopen",
            lambda *args, **kwargs: FakeResponse(),
        )
        monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free", "opencode/big-pickle"]
        assert provider_models == {
            "opencode-go-openai": [],
            "opencode-go-anthropic": [],
            "openrouter": [],
        }
        log = tmp_path / "model-probes" / "opencode-models.log"
        assert log.read_text() == "opencode/a-free\nopencode/big-pickle\n"


class TestRunGhRepoFlag:
    def test_run_gh_passes_args_through(self, monkeypatch):
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        captured = {}

        def fake_run(args, *a, **kw):
            captured["args"] = args
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        model_availability.run_gh("issue", "view", "49")
        assert captured["args"] == ["gh", "issue", "view", "49"]

    def test_read_cache_passes_repo_flag_after_subcommand(self, monkeypatch):
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        captured = {}

        def fake_run_gh(*args):
            captured["args"] = args
            return "{}"

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        model_availability.read_cache("49")
        assert captured["args"] == (
            "issue",
            "view",
            "49",
            "-R",
            "bacluc-agent/agent-todo",
            "--json",
            "body",
            "--jq",
            ".body",
        )

    def test_write_cache_passes_repo_flag_after_subcommand(self, monkeypatch):
        monkeypatch.setenv("ISSUE_REPOSITORY", "bacluc-agent/agent-todo")
        captured = {}

        def fake_run_gh(*args):
            captured["args"] = args

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        model_availability.write_cache("49", {"a": 1})
        assert captured["args"] == (
            "issue",
            "edit",
            "49",
            "-R",
            "bacluc-agent/agent-todo",
            "--body",
            '{"a": 1}',
        )

    def test_no_repo_flag_when_unset(self, monkeypatch):
        monkeypatch.delenv("ISSUE_REPOSITORY", raising=False)
        captured = []

        def fake_run_gh(*args):
            captured.append(args)
            return "{}"

        monkeypatch.setattr(model_availability, "run_gh", fake_run_gh)
        model_availability.read_cache("49")
        model_availability.write_cache("49", {"a": 1})
        assert all("-R" not in args for args in captured)


class TestOpencodeWhitelist:
    def test_openrouter_whitelist_is_free_only(self):
        patterns = model_availability.PROVIDER_WHITELISTS["openrouter"]
        assert patterns == [r"(?:-|:)free$", r"big-pickle"]
        assert model_availability.is_whitelisted("openrouter/thinkingmachines/inkling:free", patterns)
        assert model_availability.is_whitelisted("openrouter/big-pickle", patterns)
        assert not model_availability.is_whitelisted("openrouter/moonshotai/kimi-k2", patterns)
        assert not model_availability.is_whitelisted("openrouter/qwen/qwen3-max", patterns)
        assert not model_availability.is_whitelisted("openrouter/zai/GLM-4.5", patterns)

    def test_free_and_whitelisted_models_pass(self):
        patterns = model_availability.PROVIDER_WHITELISTS["opencode"]
        for model in ["opencode/a-free", "opencode/big-pickle", "opencode/qwen3.8-flash"]:
            assert model_availability.is_whitelisted(model, patterns)
        assert not model_availability.is_whitelisted("opencode/some-paid-model", patterns)

    def test_openai_whitelist_allows_gpt_6_luna_blocks_other_gpt_6(self):
        patterns = model_availability.PROVIDER_WHITELISTS["openai"]
        for model in [
            "gpt-5.3-codex-spark",
            "gpt-5.4",
            "gpt-5.4-fast",
            "gpt-5.4-mini",
            "gpt-5.4-mini-fast",
            "gpt-5.5",
            "gpt-5.5-fast",
            "gpt-5.6-luna",
            "gpt-5.6-luna-fast",
            "gpt-5.6-luna-preview",
            "gpt-6-luna",
            "gpt-6-luna-fast",
            "gpt-6-luna-preview",
            "gpt-4o",
        ]:
            assert model_availability.is_whitelisted(model, patterns)
        for model in [
            "gpt-5.6-sol",
            "gpt-5.6-sol-fast",
            "gpt-5.6-sol-preview",
            "gpt-5.6-terra",
            "gpt-5.6-terra-fast",
            "gpt-5.6-terra-preview",
            "gpt-6",
            "gpt-6-astra",
            "gpt-6-astra-fast",
            "gpt-6-sol",
        ]:
            assert not model_availability.is_whitelisted(model, patterns)


class TestModelAvailabilityAction:
    def test_model_discovery_reads_oauth_token_file_without_passing_it_to_opencode(self, tmp_path, monkeypatch):
        token_file = tmp_path / "access-token"
        token_file.write_text("test-token")
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN_FILE", str(token_file))
        monkeypatch.delenv("OPENAI_ACCESS_TOKEN", raising=False)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"models":[{"slug":"gpt-6-luna"}]}'

        monkeypatch.setattr(
            model_availability.urllib.request,
            "urlopen",
            lambda request, timeout=30: Response(),
        )
        assert model_availability.fetch_openai_oauth_model_ids() == ["gpt-6-luna"]
        assert not token_file.exists()
        assert "OPENAI_ACCESS_TOKEN_FILE" not in model_availability.opencode_env()


    def test_uses_fresh_cache_when_cli_discovery_is_unavailable(self, monkeypatch):
        checked = datetime.now(timezone.utc).isoformat()
        cache = {"opencode/a-free": {"ok": True, "checked": checked}}
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: "49")
        monkeypatch.setattr(model_availability, "read_cache", lambda _: cache)
        monkeypatch.setattr(
            model_availability,
            "discover_models",
            lambda: (_ for _ in ()).throw(
                subprocess.CalledProcessError(
                    1, ["opencode", "models", "--standalone"], stderr="Location plugins did not finish activating"
                )
            ),
        )
        monkeypatch.setattr(model_availability, "probe_candidates", lambda *args: pytest.fail())
        monkeypatch.setattr(model_availability, "write_cache", lambda *args: None)
        outputs = []
        monkeypatch.setattr(model_availability, "write_outputs", lambda *args: outputs.append(args))

        assert model_availability.main() == 0
        assert outputs[0][2] == ["opencode/a-free"]

    def test_prints_fresh_cache_summary_without_probing(self, monkeypatch, capsys):
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: None)
        monkeypatch.setattr(
            model_availability, "discover_models", lambda: (["opencode/a-free"], {})
        )
        monkeypatch.setattr(
            model_availability, "build_candidates", lambda *args: ["opencode/a-free"]
        )
        monkeypatch.setattr(
            model_availability, "select_pending", lambda *args: ([], 0)
        )
        def fail_if_probed(*args):
            raise AssertionError("fresh candidates must not be probed")

        monkeypatch.setattr(model_availability, "probe_candidates", fail_if_probed)
        monkeypatch.setattr(model_availability, "write_outputs", lambda *args: None)
        assert model_availability.main() == 0
        assert "probe results: 0 checked, 0 ok, 0 failed (1 candidates fresh)" in capsys.readouterr().out

    def test_does_not_invoke_probe_for_empty_pending(self, monkeypatch):
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: None)
        monkeypatch.setattr(model_availability, "discover_models", lambda: ([], {}))
        monkeypatch.setattr(model_availability, "build_candidates", lambda *args: [])
        monkeypatch.setattr(model_availability, "select_pending", lambda *args: ([], 0))
        calls = []
        monkeypatch.setattr(model_availability, "probe_candidates", lambda *args: calls.append(args))
        monkeypatch.setattr(model_availability, "write_outputs", lambda *args: None)
        assert model_availability.main() == 0
        assert calls == []

    def test_prints_checked_probe_summary(self, monkeypatch, capsys):
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: None)
        monkeypatch.setattr(
            model_availability, "discover_models", lambda: (["opencode/a-free", "opencode/b-free"], {})
        )
        monkeypatch.setattr(
            model_availability, "build_candidates", lambda *args: ["opencode/a-free", "opencode/b-free"]
        )
        monkeypatch.setattr(
            model_availability,
            "select_pending",
            lambda *args: (["opencode/a-free", "opencode/b-free"], 0),
        )
        monkeypatch.setattr(
            model_availability,
            "probe_candidates",
            lambda *args: {"opencode/a-free": True, "opencode/b-free": False},
        )
        monkeypatch.setattr(model_availability, "write_outputs", lambda *args: None)
        assert model_availability.main() == 0
        assert "probe results: 2 checked, 1 ok, 1 failed" in capsys.readouterr().out


class TestDiscoveryTimeout:
    def test_discovery_timeout_is_bounded(self):
        assert model_availability.DISCOVERY_TIMEOUT_SECONDS <= 120

    def test_timeout_returns_empty_and_sets_flag_without_other_discovery(self, monkeypatch, capsys):
        calls = []

        def fake_run(args, *a, **kw):
            calls.append(args)
            raise subprocess.TimeoutExpired(args, model_availability.DISCOVERY_TIMEOUT_SECONDS)

        def unexpected_urlopen(*args, **kwargs):
            raise AssertionError("urlopen must not run after a discovery timeout")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        monkeypatch.setattr(model_availability.urllib.request, "urlopen", unexpected_urlopen)

        assert model_availability.discover_models() == ([], {})
        assert model_availability.DISCOVERY_TIMED_OUT is True
        assert calls == [["opencode", "models", "--standalone"]]
        assert (
            "warning: opencode models timed out after 120s; model discovery unavailable"
            in capsys.readouterr().err.splitlines()
        )

    def test_empty_output_success_returns_empty_without_timeout_flag(self, monkeypatch, capsys):
        def fake_run(args, *a, **kw):
            if args == ["opencode", "models", "--standalone"]:
                return types.SimpleNamespace(stdout="", stderr="")
            if args == ["opencode", "debug", "config", "--standalone"]:
                kw["stdout"].write(json.dumps(CONFIG))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        monkeypatch.setattr(model_availability, "load_provider_config", lambda: {})

        assert model_availability.discover_models() == ([], {})
        assert model_availability.DISCOVERY_TIMED_OUT is False
        assert "timed out" not in capsys.readouterr().err

    def test_success_after_prior_timeout_resets_flag(self, monkeypatch):
        model_availability.DISCOVERY_TIMED_OUT = True
        monkeypatch.setattr(model_availability, "run_opencode", fake_run)
        monkeypatch.setattr(model_availability, "fetch_model_ids", lambda *a, **kw: [])

        models, _ = model_availability.discover_models()

        assert models == ["opencode/a-free"]
        assert model_availability.DISCOVERY_TIMED_OUT is False

    def test_non_timeout_subprocess_error_propagates_with_flag_clear(self, monkeypatch):
        def fake_run(args, *a, **kw):
            raise subprocess.CalledProcessError(1, args)

        monkeypatch.setattr(model_availability, "run_opencode", fake_run)

        with pytest.raises(subprocess.CalledProcessError):
            model_availability.discover_models()
        assert model_availability.DISCOVERY_TIMED_OUT is False


class TestMainDiscoveryTimeout:
    # Freshness is compared against the real clock (24h/1h TTLs), so the
    # cached timestamps must be computed relative to now, never hardcoded.
    _fresh = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    CACHE = {
        "opencode/a-free": {"ok": True, "checked": _fresh},
        "opencode/b-failed": {"ok": False, "checked": _fresh},
        "opencode/c-stale": {"ok": True, "checked": "2020-01-01T00:00:00Z"},
        "malformed": "not-a-dict",
    }

    @staticmethod
    def _timed_out_discovery():
        model_availability.DISCOVERY_TIMED_OUT = True
        return [], {}

    @staticmethod
    def _fail_if_called(name):
        def fail(*args, **kwargs):
            raise AssertionError(f"{name} must not be called when discovery times out")

        return fail

    def test_uses_unchanged_cache_for_available_outputs(self, monkeypatch, capsys):
        read_cache_calls = []
        outputs = []

        def fake_read_cache(cache_issue):
            read_cache_calls.append(cache_issue)
            return dict(self.CACHE)

        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: "49")
        monkeypatch.setattr(model_availability, "read_cache", fake_read_cache)
        monkeypatch.setattr(model_availability, "discover_models", self._timed_out_discovery)
        for name in (
            "build_candidates",
            "select_pending",
            "probe_candidates",
            "merge_results",
            "write_cache",
        ):
            monkeypatch.setattr(model_availability, name, self._fail_if_called(name))
        monkeypatch.setattr(
            model_availability,
            "write_outputs",
            lambda *args: outputs.append(args),
        )

        assert model_availability.main() == 0
        assert read_cache_calls == ["49"]
        expected_available = ["opencode/a-free"]
        assert outputs == [("49", self.CACHE, expected_available)]
        out = capsys.readouterr().out
        assert "Available models:" in out
        assert "opencode/a-free" in out
        assert "opencode/c-stale" not in out
        assert "opencode/b-failed" not in out

    def test_reports_none_with_empty_cache(self, monkeypatch, capsys):
        outputs = []
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: "49")
        monkeypatch.setattr(model_availability, "read_cache", lambda issue: {})
        monkeypatch.setattr(model_availability, "discover_models", self._timed_out_discovery)
        monkeypatch.setattr(
            model_availability,
            "write_outputs",
            lambda *args: outputs.append(args),
        )

        assert model_availability.main() == 0
        assert outputs == [("49", {}, [])]
        out = capsys.readouterr().out
        assert "Available models:" in out
        assert "(none)" in out

    def test_writes_cached_models_to_github_output(self, monkeypatch, tmp_path):
        github_output = tmp_path / "github-output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
        monkeypatch.setattr(model_availability, "resolve_cache_issue", lambda: "49")
        monkeypatch.setattr(model_availability, "read_cache", lambda issue: dict(self.CACHE))
        monkeypatch.setattr(model_availability, "discover_models", self._timed_out_discovery)

        assert model_availability.main() == 0

        output = github_output.read_text()
        assert "cache-issue=49" in output
        assert "cache-json<<CACHE_EOF" in output
        available_block = output.split("available-models<<MODELS_EOF\n", 1)[1].split(
            "\nMODELS_EOF", 1
        )[0]
        assert available_block == "opencode/a-free"


class TestRefineIssuesExitCode:
    WORKFLOW = Path(__file__).parents[3] / ".github/workflows/refine-issues.yml"

    def test_openai_selection_uses_deny_filtered_models(self):
        content = self.WORKFLOW.read_text()
        assignment = "mapfile -t openai_models < <(grep -E '^openai/' \"$available_models_file\" | grep -Ev -f scripts/model-deny-list.txt"
        assert assignment in content
        loop_start = content.index("for candidate in \\")
        loop_end = content.index("done", loop_start)
        assert '"${openai_models[@]}"' in content[loop_start:loop_end]

    @classmethod
    def _completion_tail(cls):
        lines = cls.WORKFLOW.read_text().splitlines()
        index = next(
            i
            for i, line in enumerate(lines)
            if line.strip().startswith("printf '\\nRefinement complete:")
        )
        return "\n".join(lines[index : index + 2])

    @staticmethod
    def _run(tail, refined, failed):
        return subprocess.run(
            ["bash", "-c", f"refined={refined}\nfailed={failed}\n{tail}"],
            capture_output=True,
            text=True,
        )

    def test_all_refinements_failed_fails_the_step(self):
        result = self._run(self._completion_tail(), 0, 3)
        assert result.returncode == 1
        assert "0 refined, 3 failed" in result.stdout

    def test_partial_success_still_succeeds(self):
        assert self._run(self._completion_tail(), 1, 2).returncode == 0


class TestRefineIssuesNoCandidates:
    WORKFLOW = Path(__file__).parents[3] / ".github/workflows/refine-issues.yml"

    @classmethod
    def _no_candidates_block(cls):
        lines = cls.WORKFLOW.read_text().splitlines()
        start = next(
            i
            for i, line in enumerate(lines)
            if line.strip() == 'if [[ ! -s "$candidates" ]]; then'
        )
        end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "fi")
        return "\n".join(lines[start : end + 1])

    def test_no_candidates_exits_zero_before_the_guard(self, tmp_path):
        search_json = tmp_path / "candidates.json"
        search_json.write_text("[]")
        candidates = tmp_path / "candidate-numbers.txt"
        block = self._no_candidates_block()
        script = (
            f"search_json={str(search_json)!r}\n"
            f"candidates={str(candidates)!r}\n"
            "jq -r '.[].number | tostring' \"$search_json\" > \"$candidates\"\n"
            f"{block}\n"
            # canary: the block's own `exit 0` must stop the script before the guard
            "printf 'GUARD-REACHED\\n'\n"
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", script],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "No unrefined open issues; nothing to do." in result.stdout
        assert "GUARD-REACHED" not in result.stdout

    def test_no_candidates_exit_precedes_the_guard(self):
        content = self.WORKFLOW.read_text()
        assert content.index("No unrefined open issues; nothing to do.") < content.index(
            "(( refined > 0 )) || exit 1"
        )


class TestWorkflowOpenRouterSelection:
    WORKFLOWS = [
        ".github/workflows/opencode.yml",
        ".github/workflows/refine-issues.yml",
    ]

    def test_workflows_select_openrouter_and_exclude_weak_free_models(self):
        for path in self.WORKFLOWS:
            content = Path(path).read_text()
            assert "openrouter/*)" in content
            assert '[[ -n "$OPENROUTER_API_KEY" ]]' in content
            assert "OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}" in content
            assert "model-deny-list.txt" in content

    def test_last_resort_filters_deny_list_before_free_fallback(self):
        for path in self.WORKFLOWS:
            content = Path(path).read_text()
            mapfile = content.index("mapfile -t free_models")
            give_up = content.rindex("not dispatching.' >&2")
            if path.endswith("opencode.yml"):
                filtered = content.index('filtered_models="$(grep -Ev "$deny_re" "$available_models_file")"')
                assert 'if ((grep_status > 1)); then' in content[filtered:give_up]
                assert "exit 1" in content[filtered:give_up]
                assert "${filtered_models%%$'\\n'*}" in content[filtered:give_up]
            else:
                filtered = min(
                    index
                    for index in (
                        content.find(
                            'grep -Ev -f scripts/model-deny-list.txt "$available_models_file"',
                            mapfile,
                        ),
                        content.find(
                            'grep -Ev -f "$RUNNER_TEMP/agent-runner/scripts/model-deny-list.txt" "$available_models_file"',
                            mapfile,
                        ),
                    )
                    if index >= 0
                )
            assert mapfile < filtered < give_up
            assert 'head -n1 "$available_models_file"' not in content
            assert "last resort (deny-listed)" not in content

    def test_grep_error_fails_closed(self, tmp_path):
        available = tmp_path / "available-models.txt"
        available.write_text("opencode/big-pickle\n")
        result = subprocess.run(
            [
                "bash",
                "-Eeuo",
                "pipefail",
                "-c",
                """
                grep_status=0
                filtered_models="$(grep -Ev "$deny_re" "$available_models_file")" || grep_status=$?
                if ((grep_status > 1)); then
                  printf 'Failed to apply model deny-list; refusing automatic selection.\\n' >&2
                  exit 1
                fi
                fallback_model="${filtered_models%%$'\\n'*}"
                """,
                "bash",
            ],
            env={**os.environ, "deny_re": "[", "available_models_file": str(available)},
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "Failed to apply model deny-list" in result.stderr

    def test_coordinator_validates_exact_selected_model(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        validation = content.index("- name: Validate selected model")
        coordinator = content.index("- name: Run coordinator")
        assert validation < coordinator
        assert "probe_model(sys.argv[1]" in content[validation:coordinator]

    def test_explicit_unavailable_model_does_not_fallback(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        unavailable = content.index("Explicit model request")
        fallback = content.index("Model fallback: using", unavailable)
        assert "exit 1" in content[unavailable:fallback]

    def test_explicit_deny_list_model_does_not_fallback(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        denied = content.index('if [[ -n "$requested" ]]', content.index('if grep -Eq "$deny_re"'))
        fallback = content.index("Model availability: requested", denied)
        assert '[[ -n "$requested" ]]' in content[denied:fallback]
        assert "exit 1" in content[denied:fallback]

    def test_big_pickle_is_validated_like_every_other_selected_model(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        assert "'opencode/big-pickle'" in content
        assert content.index("- name: Validate selected model") < content.index(
            "- name: Run coordinator"
        )

    def test_model_unavailable_invalidates_exact_cache_entry(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        update = content[content.index("- name: Update cache on coordinator failure") :]
        assert 'if [[ "$FATAL_PROVIDER_WIDE" == true && ( "$FATAL_REASON" == balance || "$FATAL_REASON" == auth ) ]]' in update
        assert "'. + {($model): {\"ok\": false, \"checked\": $checked}}'" in update
        assert 'fatal_provider_wide=$(jq -r \'.provider_wide == true\'' in content

    def test_empty_filtered_candidates_exit_before_dispatch(self, tmp_path):
        deny_list = tmp_path / "deny-list.txt"
        deny_list.write_text("bad-model\n")
        available = tmp_path / "available-models.txt"
        available.write_text("bad-model\n")
        result = subprocess.run(
            [
                "bash",
                "-Eeuo",
                "pipefail",
                "-c",
                """
                selection_model="$(grep -Ev -f "$1" "$2" | head -n1 || true)"
                if [[ -z "$selection_model" ]]; then
                  printf '%s\n' 'No model is available; not dispatching.' >&2
                  exit 1
                fi
                """,
                "bash",
                str(deny_list),
                str(available),
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "not dispatching" in result.stderr

    def test_deny_list_file_exists(self):
        root = Path(__file__).parents[3]
        deny_list = root / "scripts/model-deny-list.txt"
        assert deny_list.is_file()
        lines = deny_list.read_text().splitlines()
        assert lines, "deny-list must not be empty"
        for line in lines:
            assert line.strip(), "deny-list must not contain blank lines"
            assert "|" not in line, (
                "grep -f reads every line as a live pattern; comments must stay pipe-free"
            )

    def test_deny_list_excludes_known_weak_models_and_keeps_big_pickle(self):
        root = Path(__file__).parents[3]
        deny_list = root / "scripts/model-deny-list.txt"
        weak_models = [
            "opencode/nemotron-3-ultra-free",
            "opencode/muse-spark-1.3-contributor-free",
            "opencode/ling-3.0-flash-fin-free",
            "opencode/mimo-v2.5-free",
            "openrouter/cohere/north-mini-code:free",
            "openrouter/poolside/laguna-xs-2.1:free",
            "openrouter/thinkingmachines/inkling:free",
            "openrouter/dots-studio/dots-3-note-preview:free",
            "openrouter/nex-agi/nex-n2.5-pro:free",
            "openrouter/liquid/lfm-2.5:free",
            "openrouter/inclusionai/ling-3.0-flash-sante:free",
        ]
        for model in weak_models:
            result = subprocess.run(
                ["grep", "-Ev", "-f", str(deny_list)],
                input=model,
                capture_output=True,
                text=True,
            )
            assert result.returncode == 1, f"{model} must be deny-listed"
        kept = subprocess.run(
            ["grep", "-Ev", "-f", str(deny_list)],
            input="opencode/big-pickle",
            capture_output=True,
            text=True,
        )
        assert kept.returncode == 0, "opencode/big-pickle must be kept"
