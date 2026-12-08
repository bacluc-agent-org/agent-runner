"""opencode models must be probed only when the allowlist covers them."""

import model_availability


def probe(model):
    return model_availability.provider_probeable(model, {}, {})


def test_allowed_opencode_models_are_probeable():
    for model in [
        "opencode/big-pickle",
        "opencode/qwen3.8-flash",
        "opencode/glm-5",
        "opencode/kimi-k2",
        "opencode/gpt-5.6-luna",
        "opencode/some-model-free",
    ]:
        assert probe(model), f"{model} must be probeable"


def test_non_allowlisted_opencode_models_are_not_probeable():
    for model in [
        "opencode/gpt-6-luna",
        "opencode/gpt-5.6-sol",
        "opencode/some-paid-model",
        "opencode/foo-glm",
    ]:
        assert not probe(model), f"{model} must not be probeable"


def test_other_providers_stay_probeable():
    for model in [
        "openai/gpt-6-luna",
        "openrouter/some-paid-model",
        "unknown-provider/x",
    ]:
        assert probe(model), f"{model} must stay probeable"
