#!/usr/bin/env python3
"""Build the OpenCode config passed through OPENCODE_CONFIG_CONTENT."""

import argparse
import json
import os


def build_config(base_json: str, model: str, base_url: str, api_key: str) -> dict:
    config = json.loads(base_json) if base_json else {}
    config["websearch"] = {"provider": "random"}
    if model.startswith("openai/"):
        slug = model.removeprefix("openai/")
        provider = config.setdefault("provider", {})
        openai = provider.setdefault("openai", {})
        options = openai.setdefault("options", {})
        options["baseURL"] = base_url
        options["apiKey"] = api_key
        models = openai.setdefault("models", {})
        models[slug] = {"name": slug}
    return config


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    config = build_config(
        os.environ.get("OPENCODE_CONFIG_CONTENT", ""),
        args.model,
        os.environ.get("OPENAI_PROXY_URL", ""),
        os.environ.get("OPENAI_PROXY_CALLER_KEY", ""),
    )
    print(json.dumps(config, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
