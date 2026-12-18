import json
import os
import subprocess
import textwrap
import types
import urllib.error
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


@pytest.fixture(autouse=True)
def _provider_api_keys(monkeypatch):
    """Provider discovery tests exercise the real PROVIDERS loop; provide the keys.
    Runner-exported proxy/OAuth variables must not leak into the tests."""
    for name in (
        "AISIX_PROXY_URL",
        "AISIX_CALLER_KEY",
        "OPENAI_ACCESS_TOKEN",
        "OPENAI_ACCESS_TOKEN_FILE",
        "OPENAI_REFRESH_TOKEN",
        "OPENAI_OAUTH_CLIENT_ID",
        "OPENCODE_AUTH_CONTENT",
        "OPENCODE_CONFIG_CONTENT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "test-go-key")
    monkeypatch.setenv("OPENCODE_GO_2_API_KEY", "test-go-2-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")


@pytest.fixture(autouse=True)
def _reset_discovery_timeout():
    model_availability.DISCOVERY_TIMED_OUT = False
    yield
    model_availability.DISCOVERY_TIMED_OUT = False


def fake_run(args, *a, **kw):
    if args == ["opencode", "models"]:
        return types.SimpleNamespace(stdout="opencode/a-free\n")
    if args == ["opencode", "debug", "config"]:
        kw["stdout"].write(json.dumps(CONFIG))
        return types.SimpleNamespace(stdout="")
    raise AssertionError(f"unexpected args: {args}")


class TestDiscoverModels:
    @pytest.mark.parametrize(
        ("error", "diagnostic"),
        [
            (urllib.error.HTTPError("https://private.invalid", 401, "secret-token", {}, None), "OAuth authentication failed (HTTP 401)"),
            (urllib.error.HTTPError("https://private.invalid", 429, "secret-token", {}, None), "OAuth rate/quota limit (HTTP 429)"),
            (urllib.error.HTTPError("https://private.invalid", 503, "secret-token", {}, None), "OAuth catalog HTTP error (503)"),
            (urllib.error.URLError("secret-token"), "transport/response failure (URLError)"),
        ],
    )
    def test_oauth_catalog_failures_are_classified_without_secrets(
        self, monkeypatch, capsys, error, diagnostic
    ):
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "secret-token")
        monkeypatch.setattr(
            model_availability.urllib.request,
            "urlopen",
            lambda *args, **kwargs: (_ for _ in ()).throw(error),
        )

        assert model_availability.fetch_openai_oauth_model_ids() == []
        stderr = capsys.readouterr().err
        assert diagnostic in stderr
        assert "secret-token" not in stderr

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
            assert args == ["opencode", "debug", "config"]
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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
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
            if args == ["opencode", "debug", "config"]:
                config = json.loads(json.dumps(CONFIG))
                config["provider"]["openai"] = {"options": {}}
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            return fake_run(args, *a, **kw)

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_with_openai_provider)

        models, _ = model_availability.discover_models()

        assert "openai/gpt-5.6-luna" in models
        assert "openai/gpt-5.6-sol" not in models
        assert model_availability.available_models(
            {"openai/gpt-5.6-luna": {"ok": True}}, models, {}
        ) == ["openai/gpt-5.6-luna"]
        assert captured["url"].startswith("https://chatgpt.com/backend-api/codex/models?")
        assert captured["authorization"] == "Bearer test-token"
        assert captured["originator"] == "opencode"
        assert captured["beta"] == "responses=experimental"

    def test_oauth_probe_uses_aisix_and_keeps_bearer_out_of_opencode_env(self, monkeypatch):
        monkeypatch.setenv("AISIX_PROXY_URL", "http://127.0.0.1:3000/v1")
        monkeypatch.setenv("AISIX_CALLER_KEY", "aisix-caller")
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "upstream-bearer")
        monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "refresh-secret")

        env = model_availability.opencode_env("openai/gpt-6-luna")
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])

        assert config["provider"]["openai"]["options"] == {
            "baseURL": "http://127.0.0.1:3000/v1",
            "apiKey": "aisix-caller",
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

        monkeypatch.setattr(model_availability.subprocess, "run", fail_once)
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

        monkeypatch.setattr(model_availability.subprocess, "run", fail)
        with pytest.raises(subprocess.CalledProcessError) as error:
            model_availability.discover_models()

        assert error.value.returncode == 17
        assert captured["args"] == ["opencode", "models"]
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'
        assert "OPENCODE_DISABLE_DEFAULT_PLUGINS" not in captured["env"]

    def test_debug_config_preserves_builtin_providers_in_plugin_safe_environment(self, monkeypatch):
        captured = {}

        def fake_config(args, *a, **kw):
            captured["env"] = kw["env"]
            kw["stdout"].write(json.dumps(CONFIG))
            return types.SimpleNamespace(stdout="")

        monkeypatch.setattr(model_availability.subprocess, "run", fake_config)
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

    def test_discovers_openai_models_from_opencode_catalog_without_oauth_api(self, monkeypatch):
        def fake_run_with_openai(args, *a, **kw):
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="openai/gpt-5.6-luna\n")
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(CONFIG))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        def unexpected_oauth_request(*args, **kwargs):
            raise AssertionError("OpenAI models must come from the OpenCode catalog")

        monkeypatch.setattr(model_availability.urllib.request, "urlopen", unexpected_oauth_request)
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_with_openai)

        models, _ = model_availability.discover_models()

        assert models == ["openai/gpt-5.6-luna"]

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
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_env_check)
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
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_missing)
        free_models, provider_models = model_availability.discover_models()
        assert free_models == ["opencode/a-free"]
        assert provider_models == {"opencode-go-openai": ["glm-5.2"]}

    def test_config_read_failure(self, monkeypatch):
        def fail_config(args, *a, **kw):
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            raise RuntimeError("opencode failed")

        monkeypatch.setattr(model_availability.subprocess, "run", fail_config)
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
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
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
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_invalid)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="opencode/a-free\n")
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_non_string)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout=models_output)
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_filter)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout=models_output)
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(config))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(
            model_availability.urllib.request, "urlopen", lambda *a, **kw: FakeResponse()
        )
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_resolved)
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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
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
        assert model_availability.candidate_priority("opencode/a-free") == 1
        assert model_availability.candidate_priority("openrouter/zai/GLM-4.5:free") == 3

    def test_opencode_paid(self):
        assert model_availability.candidate_priority("opencode/paid-model") == 4

    def test_openai_models(self):
        assert model_availability.candidate_priority("openai/gpt-5.6-luna") == 2
        assert model_availability.candidate_priority("openai/gpt-6-luna") == 2
        assert model_availability.candidate_priority("openai/gpt-5.4") == 2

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
        assert model_availability.candidate_priority("openai/other-model") == 2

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
            "opencode/a-free",
            "openai/gpt-6-luna",
            "openrouter/anthropic/claude-sonnet-4.5",
        ]

    def test_stable_within_same_priority(self):
        candidates = ["opencode-go-openai/glm-5.3", "opencode-go-openai-2/kimi-k3"]
        assert model_availability.prioritize_candidates(candidates) == candidates


class TestSelectPending:
    def test_free_opencode_candidates_fit_budget_before_many_openai_models(self):
        now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
        candidates = [f"openai/gpt-{i}" for i in range(model_availability.PROBE_BUDGET)]
        candidates.extend(["opencode/free-a-free", "opencode/free-b-free"])

        pending, skipped = model_availability.select_pending(candidates, {}, now)

        assert pending[:2] == ["opencode/free-a-free", "opencode/free-b-free"]
        assert len(pending) == model_availability.PROBE_BUDGET
        assert skipped == 2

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


class TestAvailableModels:
    def test_free_first_then_paid(self):
        cache = {
            "opencode-go-openai/glm-5.2": {"ok": True, "checked": "x"},
            "opencode/a-free": {"ok": True, "checked": "x"},
            "opencode/b-free": {"ok": False, "checked": "x"},
            "opencode-go-openai-2/glm-5.2": {"ok": True, "checked": "x"},
        }
        assert model_availability.available_models(
            cache,
            ["opencode/a-free", "opencode/b-free"],
            {"opencode-go-openai": ["glm-5.2"], "opencode-go-openai-2": ["glm-5.2"]},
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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        assert model_availability.load_provider_base_urls() == {
            "opencode-go-openai": "https://opencode.ai/zen/go/v1",
            "opencode-go-anthropic": "https://opencode.ai/zen/go/v1/messages",
        }

    def test_returns_empty_on_failure(self, monkeypatch):
        def fail(*args, **kwargs):
            raise RuntimeError("opencode failed")

        monkeypatch.setattr(model_availability.subprocess, "run", fail)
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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        assert model_availability.probe_model("opencode/a-free", str(tmp_path))
        assert "--standalone" not in captured["args"]
        assert captured["env"]["OPENCODE_CONFIG_CONTENT"] == '{"plugin":[]}'

    def test_failed_openai_probe_logs_diagnostics_without_secrets(self, tmp_path, monkeypatch, capsys):
        probe_dir = tmp_path / "model-probes"
        probe_dir.mkdir()
        (probe_dir / "probe-openai-gpt-6-luna.log").write_text(
            "ECONNRESET token caller-key"
        )
        monkeypatch.setenv("OPENAI_ACCESS_TOKEN", "token")
        monkeypatch.setenv("AISIX_CALLER_KEY", "caller-key")

        model_availability.log_failed_openai_probes(
            {"openai/gpt-6-luna": False, "opencode/a-free": False}, str(tmp_path)
        )

        diagnostic = capsys.readouterr().err
        assert "ECONNRESET" in diagnostic
        assert "[REDACTED]" in diagnostic
        assert "token" not in diagnostic
        assert "caller-key" not in diagnostic

    def test_failed_free_probe_logs_only_sanitized_error_category(self, tmp_path, capsys):
        probe_dir = tmp_path / "model-probes"
        probe_dir.mkdir()
        (probe_dir / "probe-opencode-a-free.log").write_text(
            "request failed with HTTP 429: quota exhausted; secret-value"
        )

        model_availability.log_failed_free_probes(
            {"opencode/a-free": False}, str(tmp_path)
        )

        diagnostic = capsys.readouterr().err
        assert "opencode/a-free" in diagnostic
        assert "HTTP 429" in diagnostic
        assert "secret-value" not in diagnostic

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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        assert model_availability.probe_model("openai/gpt-6-luna", str(tmp_path))
        assert captured["args"] == [
            "opencode",
            "run",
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
            model_availability.subprocess, "run", lambda *args, **kwargs: FakeResult()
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
            model_availability.subprocess, "run", lambda *args, **kwargs: FakeResult()
        )
        assert model_availability.probe_model("opencode/a-free", str(tmp_path)) is False
        log = tmp_path / "model-probes" / "probe-opencode-a-free.log"
        assert log.read_text() == "model unavailable\n"

    def test_writes_timeout_marker(self, tmp_path, monkeypatch):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=30)

        monkeypatch.setattr(model_availability.subprocess, "run", timeout)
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
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout=FakeResult.stdout, stderr=FakeResult.stderr)
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(CONFIG))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run_logging)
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
    def test_setup_reuses_stored_oauth_and_routes_through_aisix(self):
        root = Path(__file__).parents[3]
        setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
        assert "umask 077" in setup
        assert 'python3 "$AGENT_RUNNER_SCRIPTS/refresh-token.py"' not in setup
        assert "# renovate: datasource=docker depName=ghcr.io/api7/aisix\n        AISIX_VERSION=1.8.0" in setup
        assert 'AISIX_IMAGE="ghcr.io/api7/aisix:$AISIX_VERSION"' in setup
        assert "write_auth_content" in setup
        assert 'PYTHONPATH="$AGENT_RUNNER_SCRIPTS"' in setup
        assert "OpenCode auth content is not configured" in setup
        assert "::warning::OPENCODE_AUTH_CONTENT is not valid OpenCode OAuth JSON" in setup
        assert "::warning::stored OpenCode OAuth credentials are invalid" in setup
        assert 'if ! python3 "$AGENT_RUNNER_SCRIPTS/aisix_oauth.py"; then' in setup
        assert "continuing without the OpenAI proxy" in setup
        assert "Start AISIX OAuth proxy" in setup
        assert 'if [[ ! -s "$HOME/.local/share/opencode/auth.json" ]]; then' in setup
        assert 'cp "$HOME/.local/share/opencode/auth.json" "$oauth_file"' in setup
        assert 'gh secret set CHATGPT_ACCESS_TOKEN' not in setup
        assert 'gh secret set CHATGPT_REFRESH_TOKEN' not in setup
        assert 'docker rm -f aisix-oauth-proxy' not in setup
        assert 'trap cleanup EXIT' not in setup
        assert 'rm -f "$oauth_file"' not in setup
        assert (root / "scripts/aisix_oauth.py").is_file()
        assert (root / "scripts/wait_for_opencode.sh").is_file()
        action = Path(__file__).with_name("action.yml").read_text()
        assert "OPENCODE_AUTH_CONTENT" not in action
        assert "auth.json" not in action
        assert "python3" in action

    def test_free_probe_uses_materialized_auth_without_raw_secret_environment(self, tmp_path, monkeypatch, capsys):
        auth_file = tmp_path / ".local/share/opencode/auth.json"
        auth_file.parent.mkdir(parents=True)
        auth_file.write_text('{"openai":{"type":"oauth","access":"safe-access","refresh":"safe-refresh","expires":123}}')
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("OPENCODE_AUTH_CONTENT", "untrusted raw secret")
        env = model_availability.opencode_env("opencode/example-free")
        assert "OPENCODE_AUTH_CONTENT" not in env
        assert '"access":"safe-access"' in auth_file.read_text()
        probe_logs = tmp_path / "model-probes"
        probe_logs.mkdir()
        (probe_logs / "probe-opencode-example-free.log").write_text("safe-access safe-refresh")
        model_availability.log_failed_free_probes({"opencode/example-free": False}, str(tmp_path))
        assert "safe-access" not in capsys.readouterr().err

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
                    1, ["opencode", "models"], stderr="Location plugins did not finish activating"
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

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        monkeypatch.setattr(model_availability.urllib.request, "urlopen", unexpected_urlopen)

        assert model_availability.discover_models() == ([], {})
        assert model_availability.DISCOVERY_TIMED_OUT is True
        assert calls == [["opencode", "models"]]
        assert (
            "warning: opencode models timed out after 120s; model discovery unavailable"
            in capsys.readouterr().err.splitlines()
        )

    def test_empty_output_success_returns_empty_without_timeout_flag(self, monkeypatch, capsys):
        def fake_run(args, *a, **kw):
            if args == ["opencode", "models"]:
                return types.SimpleNamespace(stdout="", stderr="")
            if args == ["opencode", "debug", "config"]:
                kw["stdout"].write(json.dumps(CONFIG))
                return types.SimpleNamespace(stdout="")
            raise AssertionError(f"unexpected args: {args}")

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        monkeypatch.setattr(model_availability, "load_provider_config", lambda: {})

        assert model_availability.discover_models() == ([], {})
        assert model_availability.DISCOVERY_TIMED_OUT is False
        assert "timed out" not in capsys.readouterr().err

    def test_success_after_prior_timeout_resets_flag(self, monkeypatch):
        model_availability.DISCOVERY_TIMED_OUT = True
        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)
        monkeypatch.setattr(model_availability, "fetch_model_ids", lambda *a, **kw: [])

        models, _ = model_availability.discover_models()

        assert models == ["opencode/a-free"]
        assert model_availability.DISCOVERY_TIMED_OUT is False

    def test_non_timeout_subprocess_error_propagates_with_flag_clear(self, monkeypatch):
        def fake_run(args, *a, **kw):
            raise subprocess.CalledProcessError(1, args)

        monkeypatch.setattr(model_availability.subprocess, "run", fake_run)

        with pytest.raises(subprocess.CalledProcessError):
            model_availability.discover_models()
        assert model_availability.DISCOVERY_TIMED_OUT is False


class TestMainDiscoveryTimeout:
    CACHE = {
        "opencode/a-free": {"ok": True, "checked": "2026-11-10T00:00:00Z"},
        "opencode/b-failed": {"ok": False, "checked": "2026-11-10T00:00:00Z"},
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
        expected_available = ["opencode/a-free", "opencode/c-stale"]
        assert outputs == [("49", self.CACHE, expected_available)]
        out = capsys.readouterr().out
        assert "Available models:" in out
        assert "opencode/a-free" in out
        assert "opencode/c-stale" in out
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
        assert available_block == "opencode/a-free\nopencode/c-stale"


class TestRefineIssuesExitCode:
    WORKFLOW = Path(__file__).parents[3] / ".github/workflows/refine-issues.yml"

    def test_openai_selection_uses_deny_filtered_models(self):
        content = self.WORKFLOW.read_text()
        assignment = "mapfile -t openai_models < <(grep -E '^openai/' \"$available_models_file\" | grep -Ev -f \"$AGENT_RUNNER_SCRIPTS/model-deny-list.txt\""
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
        ".github/workflows/hourly-issue.yml",
        ".github/workflows/refine-issues.yml",
    ]

    def test_workflows_select_openrouter_and_exclude_weak_free_models(self):
        for path in self.WORKFLOWS:
            content = Path(path).read_text()
            assert "openrouter/*)" in content
            assert '[[ -n "$OPENROUTER_API_KEY" ]]' in content
            assert "OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}" in content
            assert "model-deny-list.txt" in content

    def test_oauth_requests_are_resolved_against_verified_models(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        oauth_branch = content[content.index('if [[ "$model" == openai/* ]]'):]
        assert 'resolve_model "$requested_model"' in oauth_branch
        assert "if requested in available:" in content
        assert "Model availability: requested %q is unavailable" in oauth_branch
        assert '[[ -z "${AISIX_PROXY_URL:-}" || -z "${AISIX_CALLER_KEY:-}" ]]' in oauth_branch

    def test_openai_fallback_requires_aisix_proxy(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        case = content[content.index("              openai/*)"):content.index("              *) continue ;;")]
        assert '[[ -z "${AISIX_PROXY_URL:-}" || -z "${AISIX_CALLER_KEY:-}" ]]' in case

    def test_discovery_only_accepts_a_verified_available_model(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        discovery = content[content.index("model=\"$({ grep -oE 'coordinator:"):]
        assert 'grep -Fxq "$model" "$available_models_file"' in discovery
        assert "falling back to the verified model" in discovery

    def test_quota_retry_uses_one_verified_free_candidate_once(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        retry = content[content.index('retry_model='):content.index("printf 'Coordinator statuses", content.index('retry_model='))]
        assert '[[ "$candidate" =~ ^(opencode|openrouter)/[^[:space:]]*(big-pickle|(-free|:free))$ ]]' in retry
        assert 'grep -Eq "${deny_re:-^$}" <<<"$candidate" && continue' in retry
        assert 'openrouter/*) [[ -n "$OPENROUTER_API_KEY" ]] || continue ;;' in retry
        assert retry.count('coordinator-quota-fallback') == 1
        assert "while IFS= read -r candidate; do" in retry

    def _run_coordinator(self, tmp_path, available_models, fatal_reason="balance", retry_success=False, openrouter_key=True):
        workflow = Path(".github/workflows/opencode.yml").read_text()
        start = workflow.index(
            "          set -Eeuo pipefail",
            workflow.index("- name: Run coordinator"),
        )
        end_marker = "          exit 0"
        end = workflow.index(end_marker, start) + len(end_marker)
        script = textwrap.dedent(workflow[start:end])
        runner = tmp_path / "agent-runner/scripts"
        runner.mkdir(parents=True)
        (runner / "model-deny-list.txt").write_text("blocked-model\n")
        (runner / "progress-reporting.txt").write_text("progress\n")
        (tmp_path / "available-models.txt").write_text("\n".join(available_models) + "\n")
        calls = tmp_path / "calls"
        fake_opencode = tmp_path / "opencode"
        fake_opencode.write_text(
            "#!/usr/bin/env bash\n"
            "set -Eeuo pipefail\n"
            f"calls_file={str(calls)!r}\n"
            "count=0\n"
            "[[ -f \"$calls_file\" ]] && count=$(<\"$calls_file\")\n"
            "count=$((count + 1))\n"
            "printf '%s' \"$count\" > \"$calls_file\"\n"
            "if ((count == 1)); then\n"
            f"  printf '%s\\n' '{{\"reason\":\"{fatal_reason}\",\"model\":\"opencode-go-openai/qwen3.8-flash\"}}' > \"$RUNNER_TEMP/opencode-fatal.json\"\n"
            "  exit 1\n"
            "fi\n"
            f"{'exit 0' if retry_success else 'exit 1'}\n"
        )
        fake_opencode.chmod(0o755)
        environment = {
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "MODEL": "opencode-go-openai/qwen3.8-flash",
            "AVAILABLE_MODELS": "\n".join(available_models),
            "AGENT": "coordinator",
            "COORDINATOR_TIMEOUT": "1",
            "PROMPT": "test prompt",
            "OPENCODE_FATAL_STAGE": "coordinator",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
        }
        if openrouter_key:
            environment["OPENROUTER_API_KEY"] = "test-openrouter-key"
        else:
            environment.pop("OPENROUTER_API_KEY", None)
        output = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", script],
            env=environment,
            capture_output=True,
            text=True,
        )
        return output, int(calls.read_text())

    def test_coordinator_retries_after_exhausted_go_quota(self, tmp_path):
        result, calls = self._run_coordinator(
            tmp_path,
            ["opencode-go-openai/qwen3.8-flash", "opencode/big-pickle"],
            retry_success=True,
        )
        assert result.returncode == 0, result.stderr
        assert calls == 2
        assert "retrying once with verified free model opencode/big-pickle" in result.stdout

    def test_coordinator_does_not_retry_without_verified_free_model(self, tmp_path):
        result, calls = self._run_coordinator(
            tmp_path, ["opencode-go-openai/qwen3.8-flash"]
        )
        assert result.returncode == 1
        assert calls == 1
        assert "no verified non-denylisted free model with a configured provider key is available" in result.stdout

    def test_coordinator_retries_with_verified_openrouter_free_model(self, tmp_path):
        result, calls = self._run_coordinator(
            tmp_path,
            ["opencode-go-openai/qwen3.8-flash", "openrouter/example:free"],
            retry_success=True,
        )
        assert result.returncode == 0, result.stderr
        assert calls == 2
        assert "retrying once with verified free model openrouter/example:free" in result.stdout

    def test_coordinator_does_not_retry_openrouter_without_key(self, tmp_path):
        result, calls = self._run_coordinator(
            tmp_path,
            ["opencode-go-openai/qwen3.8-flash", "openrouter/example:free"],
            openrouter_key=False,
        )
        assert result.returncode == 1
        assert calls == 1

    def test_hourly_issue_prefers_qwen_before_free_fallbacks(self):
        content = Path(".github/workflows/hourly-issue.yml").read_text()
        start = content.index("for candidate in \\")
        end = content.index("; do", start)
        candidates = content[start:end]
        assert candidates.index("'opencode-go-openai/qwen3.8-flash'") < candidates.index(
            '"${free_models[@]}"'
        )
        assert candidates.index("'opencode-go-openai-2/qwen3.8-flash'") < candidates.index(
            '"${free_models[@]}"'
        )
        assert candidates.index("'opencode-go-openai/qwen3.8-flash'") < candidates.index(
            "'opencode-go-openai-2/qwen3.8-flash'"
        )

    def test_hourly_issue_retries_nonzero_selector_invocations_on_other_eligible_models(self):
        content = Path(".github/workflows/hourly-issue.yml").read_text()
        assert '"${free_models[@]}"' in content
        assert "Selection failed (opencode=%s); not dispatching." in content
        assert 'grep -Ev -f "$AGENT_RUNNER_SCRIPTS/model-deny-list.txt"' in content

    def test_hourly_issue_uses_weak_free_model_only_as_last_resort(self):
        content = Path(".github/workflows/hourly-issue.yml").read_text()
        assert "mapfile -t free_models" in content
        assert '"${free_models[@]}"' in content
        assert "last resort (deny-list filtered)" in content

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
                            'grep -Ev -f "$AGENT_RUNNER_SCRIPTS/model-deny-list.txt" "$available_models_file"',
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

    def test_opencode_loads_deny_list_for_all_selections(self):
        """Verify opencode.yml loads the deny-list regardless of explicit request."""
        content = Path(".github/workflows/opencode.yml").read_text()
        # Deny-list should be loaded unconditionally (not inside 'if [[ -z "$requested" ]]')
        deny_load = content.index('deny_file="$RUNNER_TEMP/agent-runner/scripts/model-deny-list.txt"')
        requested_check = content.index('requested="${MODEL_TEXT:-}"')
        # The deny-list load should come after requested is determined but not be gated by it
        assert deny_load > requested_check
        # Should not have the old gated pattern
        assert 'if [[ -z "$requested" ]]; then' not in content[deny_load:deny_load+200]

    def test_opencode_falls_back_for_deny_listed_explicit_request(self, tmp_path):
        """Explicit request for a deny-listed model should fall back, not fail closed."""
        deny_list = tmp_path / "deny-list.txt"
        deny_list.write_text("bad-model\n")
        available = tmp_path / "available-models.txt"
        available.write_text("bad-model\ngood-model\n")
        fallback = "good-model"
        result = subprocess.run(
            [
                "bash",
                "-Eeuo",
                "pipefail",
                "-c",
                """
                deny_re="$(awk '!/^[[:space:]]*(#|$)/' "$1" | paste -sd'|' -)"
                [[ -n "$deny_re" ]] || deny_re='^$'
                requested_model="bad-model"
                resolved="bad-model"
                if grep -Eq "$deny_re" <<<"$resolved"; then
                  if [[ -n "$2" ]]; then
                    printf 'fallback: %s\n' "$2"
                    exit 0
                  else
                    printf 'no fallback\n' >&2
                    exit 1
                  fi
                fi
                printf 'no deny match\n'
                """,
                "bash",
                str(deny_list),
                fallback,
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "fallback: good-model" in result.stdout

    def test_opencode_filters_deny_listed_openai_dispatches(self):
        content = Path(".github/workflows/opencode.yml").read_text()
        assert "- openai/gpt-6-luna" not in content
        assert 'grep -E \'^openai/\' "$available_models_file" | grep -Ev "$deny_re"' in content
        explicit_guard = content.index('if [[ "$model" == openai/* ]] && grep -Eq "$deny_re"')
        oauth_guard = content.index('if [[ "$model" == openai/* ]] && [[ -z "${AISIX_PROXY_URL:-}"')
        resolver = content.index('IFS=$\'\\t\' read -r resolution resolved < <(resolve_model "$requested_model")')
        coordinator_guard = content.index('if [[ "$MODEL" == openai/* ]] && [[ -n "$deny_re" ]]')
        coordinator_dispatch = content.index('opencode run "${coordinator_standalone_args[@]}"')
        assert explicit_guard < oauth_guard < resolver
        assert coordinator_guard < coordinator_dispatch

    def test_setup_does_not_refresh_or_rotate_openai_auth(self):
        content = Path(".github/actions/setup-opencode/action.yml").read_text()
        assert 'OPENCODE_AUTH_CONTENT="$(jq -cn --arg refresh "$OPENAI_REFRESH_TOKEN"' not in content
        assert 'PYTHONPATH="$AGENT_RUNNER_SCRIPTS" python3 "$AGENT_RUNNER_SCRIPTS/refresh-token.py"' not in content
        assert 'gh secret set CHATGPT_ACCESS_TOKEN' not in content
        assert 'gh secret set CHATGPT_REFRESH_TOKEN' not in content

    def test_setup_consumes_the_opencode_auth_schema(self):
        content = Path(".github/actions/setup-opencode/action.yml").read_text()
        assert "jq -e '.openai.type == \"oauth\" and .openai.access != \"\" and .openai.refresh != \"\" and (.openai.expires | type == \"number\" and floor == . and . > (now * 1000))'" in content
        assert 'OPENAI_ACCESS_TOKEN="$(jq -r \'.openai.access\' "$oauth_file")"' in content
        assert 'OPENAI_REFRESH_TOKEN="$(jq -r \'.openai.refresh\' "$oauth_file")"' in content
        assert '.access_token' not in content
        assert '.refresh_token' not in content
        assert '.expires_at' not in content
