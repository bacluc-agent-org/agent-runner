#!/usr/bin/env python3
"""Probe model availability and merge results into the cache issue."""

import concurrent.futures
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime, timezone

AVAILABLE_TTL_HOURS = 24
# Trade-off: 1h re-probes failures twice as often, halving recovery latency for wrongly-marked models.
FAILED_TTL_HOURS = 1
FREE_PATTERNS = [r"(?:-|:)free$", r"big-pickle"]
PROVIDER_WHITELISTS: dict[str, list[str]] = {
    "openrouter": [r"(?:-|:)free$", r"big-pickle"],
    "opencode": [r"(?:-|:)free$", r"big-pickle", r"glm", r"gpt-5\.6-luna", r"qwen", r"kimi"],
    # gpt-5.6-sol/terra and gpt-6 (except gpt-6-luna) excluded: too expensive; widen past gpt- if openai ships non-gpt names
    "openai": [r"^gpt-(?!(5\.6-(sol|terra)|6(?!-luna))).*$"],
}
PROVIDERS = (
    ("opencode-go-openai", "OPENCODE_GO_API_KEY"),
    ("opencode-go-openai-2", "OPENCODE_GO_2_API_KEY"),
    ("opencode-go-anthropic", "OPENCODE_GO_API_KEY"),
    ("opencode-go-anthropic-2", "OPENCODE_GO_2_API_KEY"),
    ("openrouter", "OPENROUTER_API_KEY"),
)
MAX_CONCURRENT = 5
PROBE_TIMEOUT_SECONDS = 30
PROBE_BUDGET = 30
PROBE_PROMPT = "Respond with exactly OK."
CACHE_ISSUE_TITLE = "model-discovery cache"
DISCOVERY_TIMEOUT_SECONDS = 120
DISCOVERY_TIMED_OUT = False
GITHUB_ISSUE_BODY_LIMIT = 65536
OPENAI_CODEX_MODELS_URL = "https://chatgpt.com/backend-api/codex/models?client_version=2.2.5"


def run_gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def _terminate_group(proc):
    """Kill the child's whole process group; opencode leaks running npm
    installs after it exits (agent-todo#519)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)  # start_new_session ⇒ pgid == pid; do NOT use os.getpgid after reap
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_opencode(cmd, **kwargs):
    """subprocess.run-shaped helper that never leaks opencode descendants."""
    capture = kwargs.pop("capture_output", False)
    if capture:
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    check = kwargs.pop("check", False)
    timeout = kwargs.pop("timeout", None)
    with subprocess.Popen(cmd, start_new_session=True, **kwargs) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate_group(proc)
            out, err = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)
        _terminate_group(proc)  # also on success/early exit — that is the observed leak
        if check and proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, cmd, out, err)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def opencode_env(model_id: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("OPENAI_ACCESS_TOKEN", None)
    env.pop("OPENAI_ACCESS_TOKEN_FILE", None)
    env.pop("OPENAI_REFRESH_TOKEN", None)
    config = {"plugin": []}
    proxy_url = os.environ.get("OPENAI_PROXY_URL")
    caller_key = os.environ.get("OPENAI_PROXY_CALLER_KEY")
    if proxy_url and caller_key:
        config["provider"] = {
            "openai": {"options": {"baseURL": proxy_url, "apiKey": caller_key}}
        }
    if model_id and model_id.startswith("openai/"):
        model = model_id.removeprefix("openai/")
        config.setdefault("provider", {}).setdefault("openai", {})["models"] = {
            model: {"name": model}
        }
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, separators=(",", ":"))
    return env


def issue_repo() -> str:
    return os.environ.get("ISSUE_REPOSITORY", "")


def repo_flag() -> list[str]:
    repo = issue_repo().strip()
    return ["-R", repo] if repo else []


def resolve_cache_issue() -> str | None:
    """Cache issue number: MODEL_AVAILABILITY_CACHE_ISSUE env, else auto-detect by title."""
    env_issue = os.environ.get("MODEL_AVAILABILITY_CACHE_ISSUE", "").strip()
    if env_issue:
        return env_issue
    repo = issue_repo()
    if not repo:
        print("warning: ISSUE_REPOSITORY not set; cannot auto-detect the cache issue", file=sys.stderr)
        return None
    try:
        query = f"search/issues?q=repo:{repo}+is:issue+in:title+%22{CACHE_ISSUE_TITLE.replace(' ', '+')}%22"
        number = run_gh("api", query, "--jq", ".items[0].number // empty").strip()
        return number or None
    except Exception as e:
        print(f"warning: failed to auto-detect the cache issue: {e}", file=sys.stderr)
        return None


def read_cache(cache_issue: str) -> dict:
    try:
        body = run_gh(
            "issue", "view", str(cache_issue), *repo_flag(), "--json", "body", "--jq", ".body"
        )
        cache = json.loads(body)
        return cache if isinstance(cache, dict) else {}
    except Exception:
        return {}


def write_cache(cache_issue: str, cache: dict) -> None:
    body = json.dumps(cache)
    if len(body.encode("utf-8")) > GITHUB_ISSUE_BODY_LIMIT:
        print(
            f"warning: cache body is {len(body.encode('utf-8'))} bytes, exceeding the "
            f"{GITHUB_ISSUE_BODY_LIMIT}-byte GitHub issue limit; cache not updated",
            file=sys.stderr,
        )
        return
    try:
        run_gh("issue", "edit", str(cache_issue), *repo_flag(), "--body", body)
    except Exception as e:
        print(
            f"warning: failed to write cache issue {cache_issue}: {e}: {getattr(e, 'stderr', '') or ''}",
            file=sys.stderr,
        )


def is_whitelisted(model_id: str, patterns: list[str]) -> bool:
    return any(re.search(pattern, model_id, re.IGNORECASE) for pattern in patterns)


def parse_whitelisted_models(opencode_models_output: str) -> list[str]:
    free = []
    rest = []
    for line in opencode_models_output.splitlines():
        line = line.strip()
        if not line:
            continue
        provider, _, model_id = line.partition("/")
        provider_patterns = PROVIDER_WHITELISTS.get(provider, [r".*"])
        if not is_whitelisted(model_id or provider, provider_patterns):
            continue
        (free if is_whitelisted(model_id or provider, FREE_PATTERNS) else rest).append(line)
    return sorted(set(free)) + sorted(set(rest))


def parse_go_model_ids(models_json: str) -> list[str]:
    try:
        data = json.loads(models_json)
        return sorted(set(m["id"] for m in data.get("data", []) if m.get("id")))
    except (json.JSONDecodeError, AttributeError, TypeError):
        return []


def strip_jsonc(text: str) -> str:
    lines = []
    for line in text.splitlines():
        out = []
        in_string = False
        i = 0
        while i < len(line):
            char = line[i]
            if in_string:
                if char == "\\":
                    out.append(line[i : i + 2])
                    i += 2
                    continue
                if char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "/" and line[i + 1 : i + 2] == "/":
                break
            out.append(char)
            i += 1
        lines.append("".join(out))
    return re.sub(r",(\s*[}\]])", r"\1", "\n".join(lines))


def providers_from_raw_config(config: object) -> dict[str, dict[str, str | None]]:
    providers = config.get("provider") if isinstance(config, dict) else None
    if not isinstance(providers, dict):
        return {}
    result = {}
    for name, provider in providers.items():
        if not isinstance(provider, dict):
            continue
        options = provider.get("options", {})
        if not isinstance(options, dict):
            continue
        result[name] = {"baseURL": options.get("baseURL"), "apiKey": options.get("apiKey")}
    return result


def load_provider_config() -> dict[str, dict[str, str | None]]:
    """{provider: {"baseURL": str, "apiKey": str | None}} from `opencode debug config`."""
    tmp_path = None
    try:
        # `opencode debug config` truncates stdout at 65536 bytes when stdout is a
        # pipe (opencode bug); redirect to a file so the full config is captured.
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tmp:
            tmp_path = tmp.name
            run_opencode(
                ["opencode", "debug", "config", "--standalone"],
                check=True,
                stdout=tmp,
                text=True,
                timeout=60,
                env=opencode_env(),
            )
        with open(tmp_path, encoding="utf-8") as fh:
            config = json.load(fh)
    except Exception as e:
        print(f"warning: failed to read opencode config: {e}", file=sys.stderr)
        return {}
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    if isinstance(config, dict):
        return providers_from_raw_config(config)
    if not isinstance(config, list):
        return {}

    result = {}

    def merge_config(source: object) -> None:
        for name, options in providers_from_raw_config(source).items():
            current = result.setdefault(name, {"baseURL": None, "apiKey": None})
            for key, value in options.items():
                if value is not None:
                    current[key] = value

    for document in config:
        path = document.get("path") if isinstance(document, dict) else None
        if not isinstance(path, str) or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                merge_config(json.loads(strip_jsonc(fh.read())))
        except (OSError, json.JSONDecodeError) as e:
            print(f"warning: failed to parse config file {path}: {e}", file=sys.stderr)
    try:
        merge_config(json.loads(opencode_env()["OPENCODE_CONFIG_CONTENT"]))
    except (KeyError, json.JSONDecodeError):
        pass
    if result:
        return result
    for document in config:
        info = document.get("info") if isinstance(document, dict) else None
        providers = info.get("providers") if isinstance(info, dict) else None
        if not isinstance(providers, dict):
            continue
        for name, provider in providers.items():
            settings = provider.get("settings") if isinstance(provider, dict) else None
            if isinstance(settings, dict):
                key = settings.get("apiKey")
                result[name] = {
                    "baseURL": settings.get("baseURL"),
                    "apiKey": key if isinstance(key, str) and key != "***" else None,
                }
    return result


def load_provider_base_urls() -> dict[str, str]:
    """Run `opencode debug config`, return {provider_id: baseURL} for providers with a baseURL."""
    return {
        name: info["baseURL"]
        for name, info in load_provider_config().items()
        if info["baseURL"]
    }


def provider_probeable(model_id: str, provider_config: dict, env: dict) -> bool:
    """True if the model's provider can be probed. Built-in/unknown providers pass;
    configured providers need an absolute baseURL and an apiKey (resolved value or {env:NAME})."""
    provider = model_id.split("/", 1)[0] if "/" in model_id else ""
    if not provider:
        return True
    if provider == "openai":
        return True
    if provider not in provider_config:
        return True
    info = provider_config[provider]
    if not isinstance(info, dict):
        return False
    base_url = info.get("baseURL")
    if not valid_base_url(base_url):
        return False
    api_key = info.get("apiKey")
    if isinstance(api_key, str) and api_key.startswith("{env:") and api_key.endswith("}"):
        return bool(env.get(api_key[5:-1]))
    if api_key == "***" or api_key is None:
        key_env = next((key for name, key in PROVIDERS if name == provider), None)
        if key_env:
            return bool(env.get(key_env))
    return bool(api_key)


def valid_base_url(base_url: object) -> bool:
    if not isinstance(base_url, str):
        return False
    try:
        parsed = urlsplit(base_url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc and parsed.hostname)
    except ValueError:
        return False


def models_endpoint_for(base_url: str) -> str:
    """Anthropic-style baseURLs end in /messages; the models endpoint is always <api-root>/models."""
    return base_url.rstrip("/").removesuffix("/messages") + "/models"


def fetch_model_ids(endpoint: str, api_key: str | None = None) -> list[str]:
    """GET the v1/models endpoint with curl User-Agent + x-opencode-session; [] + warning on failure."""
    try:
        session_id = os.urandom(16).hex()
        headers = {"x-opencode-session": session_id, "User-Agent": "curl/8.5.0"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(endpoint, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return parse_go_model_ids(response.read().decode())
    except Exception as e:
        print(f"warning: failed to discover models from {endpoint}: {e}", file=sys.stderr)
        return []


def fetch_openai_oauth_model_ids() -> list[str]:
    """Fetch the account's ChatGPT/Codex model catalog with the standalone OAuth token."""
    access_token = os.environ.get("OPENAI_ACCESS_TOKEN")
    token_file = os.environ.get("OPENAI_ACCESS_TOKEN_FILE")
    if token_file:
        try:
            access_token = Path(token_file).read_text(encoding="utf-8")
        except OSError:
            access_token = None
        finally:
            try:
                Path(token_file).unlink()
            except OSError:
                pass
    if not access_token:
        return []

    request = urllib.request.Request(
        OPENAI_CODEX_MODELS_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Originator": "opencode",
            "User-Agent": "opencode/2.1.4",
            "OpenAI-Beta": "responses=experimental",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode())
        return sorted(
            {
                model["slug"].strip()
                for model in payload.get("models", [])
                if isinstance(model, dict)
                and isinstance(model.get("slug"), str)
                and model["slug"].strip()
                and model.get("supported_in_api") is not False
            }
        )
    except Exception as e:
        print(f"warning: failed to discover models from {OPENAI_CODEX_MODELS_URL}: {e}", file=sys.stderr)
        return []


def discover_models() -> tuple[list[str], dict[str, list[str]]]:
    """whitelisted_models from `opencode models`; provider_models: {provider: model_ids} per provider."""
    global DISCOVERY_TIMED_OUT
    DISCOVERY_TIMED_OUT = False
    for attempt in range(5):
        try:
            result = run_opencode(
                ["opencode", "models", "--standalone"],
                check=True,
                capture_output=True,
                text=True,
                timeout=DISCOVERY_TIMEOUT_SECONDS,
                env=opencode_env(),
            )
            break
        except subprocess.CalledProcessError as e:
            if "Location plugins did not finish activating" not in (e.stderr or "") or attempt == 4:
                print(f"ERROR: {e}\n{e.stderr or ''}", file=sys.stderr)
                raise
            time.sleep(2**attempt)
        except subprocess.TimeoutExpired:
            DISCOVERY_TIMED_OUT = True
            print(
                f"warning: opencode models timed out after {DISCOVERY_TIMEOUT_SECONDS}s; model discovery unavailable",
                file=sys.stderr,
            )
            return [], {}
        else:
            break
    log_dir = os.path.join(
        os.environ.get("RUNNER_TEMP") or tempfile.gettempdir(), "model-probes"
    )
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "opencode-models.log"), "w") as handle:
            handle.write(result.stdout)
            handle.write(getattr(result, "stderr", ""))
    except OSError:
        pass
    whitelisted_models = parse_whitelisted_models(result.stdout)
    openai_patterns = PROVIDER_WHITELISTS["openai"]
    whitelisted_models.extend(
        f"openai/{model}"
        for model in fetch_openai_oauth_model_ids()
        if is_whitelisted(model, openai_patterns)
    )
    provider_config = load_provider_config()
    base_urls = {
        name: info["baseURL"]
        for name, info in provider_config.items()
        if valid_base_url(info["baseURL"])
    }
    kept, dropped = [], []
    for model in whitelisted_models:
        (kept if provider_probeable(model, provider_config, os.environ) else dropped).append(model)
    if dropped:
        providers = sorted({m.split("/", 1)[0] for m in dropped})
        print(
            f"warning: skipping {len(dropped)} models from unprobeable providers: {', '.join(providers)}",
            file=sys.stderr,
        )
    whitelisted_models = kept
    provider_models = {}
    for provider, key_env in PROVIDERS:
        base_url = base_urls.get(provider)
        if not valid_base_url(base_url):
            print(f"warning: no valid baseURL configured for {provider}", file=sys.stderr)
            continue
        api_key = os.environ.get(key_env)
        if not api_key:
            print(f"warning: no API key configured for {provider}", file=sys.stderr)
            continue
        model_ids = fetch_model_ids(models_endpoint_for(base_url), api_key=api_key)
        patterns = PROVIDER_WHITELISTS.get(provider, [r".*"])
        if patterns:
            model_ids = [m for m in model_ids if is_whitelisted(m, patterns)]
        provider_models[provider] = model_ids
    return whitelisted_models, provider_models


def build_candidates(
    whitelisted_models: list[str], provider_models: dict[str, list[str]], env: dict
) -> list[str]:
    candidates = []
    for provider, key_env in PROVIDERS:
        if not env.get(key_env):
            continue
        for model in provider_models.get(provider, []):
            candidates.append(f"{provider}/{model}")
    candidates.extend(whitelisted_models)
    return list(dict.fromkeys(candidates))


def is_cache_fresh(entry, now: datetime) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return False
    ttl_hours = AVAILABLE_TTL_HOURS if entry["ok"] else FAILED_TTL_HOURS
    try:
        checked = datetime.fromisoformat(entry["checked"].replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError):
        return False
    return (now - checked).total_seconds() < ttl_hours * 3600


def candidate_priority(candidate: str) -> int:
    """Lower = probed first. Workflow-critical models beat everything else."""
    provider, _, model = candidate.partition("/")
    if model == "big-pickle" or candidate == "big-pickle":
        return 0
    if candidate in ("opencode-go-openai/qwen3.8-flash", "opencode-go-openai-2/qwen3.8-flash"):
        return 1
    free = is_whitelisted(model, FREE_PATTERNS)
    if provider == "opencode":
        return 2 if free else 4
    if provider == "openai":
        return 1
    if re.search(r"gpt", model, re.IGNORECASE):
        return 2 if provider in ("opencode-go-openai", "opencode-go-openai-2") else 6
    if provider == "openrouter":
        return 3 if free else 7
    if provider in ("opencode-go-openai", "opencode-go-openai-2"):
        return 5
    if provider in ("opencode-go-anthropic", "opencode-go-anthropic-2"):
        return 6
    return 7


def prioritize_candidates(candidates: list[str]) -> list[str]:
    """Stable sort by candidate_priority; input order preserved within a priority."""
    return sorted(candidates, key=candidate_priority)


def select_pending(candidates: list[str], cache: dict, now: datetime) -> tuple[list[str], int]:
    """Stale candidates, highest priority first, capped at PROBE_BUDGET.

    Returns (pending, skipped_count) so main() can report truncation.
    """
    all_pending = [c for c in candidates if not is_cache_fresh(cache.get(c), now)]
    pending = prioritize_candidates(all_pending)[:PROBE_BUDGET]
    return pending, len(all_pending) - len(pending)


def _write_probe_log(log_path: str, content: str) -> None:
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "w") as handle:
            handle.write(content)
    except OSError:
        pass


def has_go_usage_limit(candidate: str, work_dir: str) -> bool:
    log_path = os.path.join(
        work_dir, "model-probes", "probe-" + candidate.replace("/", "-") + ".log"
    )
    try:
        return "GoUsageLimit" in Path(log_path).read_text()
    except OSError:
        return False


def go_usage_limit_provider(candidate: str, work_dir: str) -> str | None:
    provider = candidate.split("/", 1)[0]
    fatal_path = os.path.join(work_dir, "opencode-fatal.json")
    try:
        fatal_message = Path(fatal_path).read_text()
    except OSError:
        fatal_message = ""
    if provider.startswith("opencode-go-") and (
        has_go_usage_limit(candidate, work_dir)
        or re.search(r"GoUsageLimit|OpenCode Go .*usage limit", fatal_message, re.IGNORECASE)
    ):
        return provider
    return None


def probe_model(
    candidate: str, work_dir: str, timeout: int = PROBE_TIMEOUT_SECONDS
) -> bool:
    probe_dir = os.path.join(work_dir, "probe-" + candidate.replace("/", "-"))
    os.makedirs(probe_dir, exist_ok=True)
    log_path = os.path.join(work_dir, "model-probes", "probe-" + candidate.replace("/", "-") + ".log")
    # noinspection broad-exception
    try:
        command = ["opencode", "run", "--standalone"]
        command.extend(["--model", candidate, PROBE_PROMPT])
        result = run_opencode(
            command,
            cwd=probe_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=opencode_env(candidate),
        )
    except Exception as e:
        _write_probe_log(log_path, f"ERROR: {e}\n")
        _write_probe_log(log_path, f"TIMEOUT after {timeout}s\n")
        return False
    _write_probe_log(log_path, result.stdout + result.stderr)
    text = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", result.stdout)
    return result.returncode == 0 and re.fullmatch(r"\s*OK\.?\s*", text) is not None


def probe_candidates(candidates: list[str], work_dir: str) -> dict[str, bool]:
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT) as executor:
        futures = {
            executor.submit(probe_model, candidate, work_dir): candidate
            for candidate in candidates
        }
        for future in concurrent.futures.as_completed(futures):
            candidate = futures[future]
            try:
                success = future.result()
                results[candidate] = success
                if not success and candidate.startswith("opencode-go-") and has_go_usage_limit(
                    candidate, work_dir
                ):
                    results[f"@provider-wide:{candidate.split('/', 1)[0]}"] = False
            except Exception:
                results[candidate] = False
    return results


def merge_results(cache: dict, results: dict[str, bool], checked: str) -> dict:
    merged = dict(cache)
    unavailable_providers = {
        candidate.removeprefix("@provider-wide:")
        for candidate in results
        if candidate.startswith("@provider-wide:")
    }
    for candidate, ok in results.items():
        if candidate.startswith("@provider-wide:"):
            continue
        merged[candidate] = {"ok": ok, "checked": checked}
    for candidate in merged:
        if candidate.split("/", 1)[0] in unavailable_providers:
            merged[candidate] = {"ok": False, "checked": checked}
    return merged


def log_failed_openai_probes(results: dict[str, bool], work_dir: str) -> None:
    secrets = [
        value
        for value in (os.environ.get("OPENAI_ACCESS_TOKEN"), os.environ.get("OPENAI_PROXY_CALLER_KEY"))
        if value
    ]
    for candidate, success in results.items():
        if not candidate.startswith("openai/") or success:
            continue
        log_path = os.path.join(work_dir, "model-probes", "probe-" + candidate.replace("/", "-") + ".log")
        try:
            diagnostic = Path(log_path).read_text()
        except OSError:
            continue
        for secret in secrets:
            diagnostic = diagnostic.replace(secret, "[REDACTED]")
        print(f"OpenAI OAuth probe failed ({candidate}):\n{diagnostic}", file=sys.stderr)


def available_models(
    cache: dict,
    whitelisted_models: list[str],
    provider_models: dict[str, list[str]],
    now: datetime,
) -> list[str]:
    available = []
    for model in whitelisted_models:
        if is_cache_fresh(cache.get(model), now) and cache[model]["ok"]:
            available.append(model)
    for provider, _ in PROVIDERS:
        for model in provider_models.get(provider, []):
            candidate = f"{provider}/{model}"
            if is_cache_fresh(cache.get(candidate), now) and cache[candidate]["ok"]:
                available.append(candidate)
    return list(dict.fromkeys(available))


def write_outputs(cache_issue: str | None, cache: dict, available: list[str]) -> None:
    lines = [
        f"cache-issue={cache_issue or ''}",
        "cache-json<<CACHE_EOF",
        json.dumps(cache),
        "CACHE_EOF",
        "available-models<<MODELS_EOF",
        *available,
        "MODELS_EOF",
        "",
    ]
    output = "\n".join(lines)
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a") as handle:
            handle.write(output)
    else:
        print(output, end="")


def main() -> int:
    cache_issue = resolve_cache_issue()
    cache = {}
    if cache_issue is not None:
        cache = read_cache(cache_issue)
    now = datetime.now(timezone.utc)
    try:
        whitelisted_models, provider_models = discover_models()
    except subprocess.CalledProcessError as e:
        if "Location plugins did not finish activating" not in (e.stderr or "") or not cache:
            raise
        whitelisted_models = [
            model
            for model, entry in cache.items()
            if isinstance(entry, dict) and entry.get("ok") is True and is_cache_fresh(entry, now)
        ]
        if not whitelisted_models:
            raise
        print(
            f"warning: model discovery unavailable; reusing {len(whitelisted_models)} fresh cached models",
            file=sys.stderr,
        )
        provider_models = {}
    if DISCOVERY_TIMED_OUT:
        available = [
            model
            for model, entry in cache.items()
            if isinstance(entry, dict) and entry.get("ok") is True and is_cache_fresh(entry, now)
        ]
        write_outputs(cache_issue, cache, available)
        print("Available models:")
        print("\n".join(available) if available else "(none)")
        return 0
    candidates = build_candidates(whitelisted_models, provider_models, os.environ)
    pending, skipped = select_pending(candidates, cache, now)
    if skipped:
        print(
            f"warning: {skipped} stale candidates skipped (probe budget {PROBE_BUDGET})",
            file=sys.stderr,
        )
    work_dir = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    results = probe_candidates(pending, work_dir) if pending else {}
    log_failed_openai_probes(results, work_dir)
    ok = sum(1 for v in results.values() if v)
    if pending:
        print(f"probe results: {len(results)} checked, {ok} ok, {len(results) - ok} failed")
    else:
        fresh = len(candidates) - skipped
        print(f"probe results: 0 checked, 0 ok, 0 failed ({fresh} candidates fresh)")
    checked = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    # Re-read the cache right before updating to avoid clobbering concurrent runs' updates
    if cache_issue is not None:
        cache = read_cache(cache_issue) or cache
    cache = merge_results(cache, results, checked)
    if cache_issue is not None:
        write_cache(cache_issue, cache)
    available = available_models(cache, whitelisted_models, provider_models, now)
    write_outputs(cache_issue, cache, available)
    print("Available models:")
    print("\n".join(available) if available else "(none)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
