import importlib.util
import inspect
import json
import os
import subprocess
import time
import types
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "chatgpt_login", Path(__file__).with_name("chatgpt-login.py")
)
assert spec and spec.loader
chatgpt_login = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chatgpt_login)


def test_build_auth_json_shape():
    auth = chatgpt_login.build_auth_json("acc", "ref", 1234567890000)
    assert auth == {
        "openai": {"type": "oauth", "access": "acc", "refresh": "ref", "expires": 1234567890000}
    }


def test_step_for_nested_consent_route():
    assert chatgpt_login._step_for_path("/sign-in-with-chatgpt/codex/consent") == "consent"


def test_status_payload_describes_email_verification_and_unknown_routes():
    verification = chatgpt_login._status_payload(
        types.SimpleNamespace(
            url="https://auth.openai.com/email-verification",
            title=lambda: "Verify your email",
        ),
        blocking="email verification required",
        code_ready=False,
        cdp_port=9222,
    )
    assert verification == {
        "step": "email-verification",
        "url": "https://auth.openai.com/email-verification",
        "title": "Verify your email",
        "blocking": "email verification required",
        "code_ready": False,
    }

    verification_default = chatgpt_login._status_payload(
        types.SimpleNamespace(
            url="https://auth.openai.com/email-verification",
            title=lambda: "Verify your email",
        ),
        blocking=None,
        code_ready=False,
        cdp_port=9222,
    )
    assert verification_default["blocking"] == (
        "email verification required; no inbox/OTP source is configured, "
        "so use an allowed auth route"
    )

    unknown = chatgpt_login._status_payload(
        types.SimpleNamespace(url="https://auth.openai.com/unexpected", title=lambda: "Unexpected"),
        blocking=None,
        code_ready=False,
        cdp_port=9333,
    )
    assert unknown["step"] == "unknown"
    assert unknown["blocking"] == "unknown authentication route; use status/step/goto/snapshot primitives to adapt the login path"


def test_start_failure_cleanup_closes_resources_and_removes_state(tmp_path, monkeypatch):
    browser = types.SimpleNamespace(close=lambda: setattr(browser, "closed", True), closed=False)
    callback = types.SimpleNamespace(close=lambda: setattr(callback, "closed", True), closed=False)
    state_file = tmp_path / "state.json"
    state_file.write_text("{}")
    monkeypatch.setattr(chatgpt_login, "STATE_FILE", state_file)
    chatgpt_login._cleanup_start_resources(browser, callback)
    assert browser.closed and callback.closed
    assert not state_file.exists()


def test_build_auth_json_rejects_non_positive_expiry():
    for expires in (0, -1, True):
        with pytest.raises(ValueError):
            chatgpt_login.build_auth_json("acc", "ref", expires)


@pytest.mark.parametrize(
    "url",
    [
        "https://auth.openai.com/log-in",
        "https://auth.openai.com:443/log-in",
        "https://login.openai.com/log-in",
        "https://auth.chat.openai.com/log-in",
        "https://chatgpt.com/auth/login?next=/",
        "https://chatgpt.com/log-in",
        "https://www.chatgpt.com/",
        "https://chat.openai.com/auth/callback#code",
        "http://localhost:1455/auth/callback",
    ],
)
def test_is_auth_page_url_accepts_auth_pages(url):
    assert chatgpt_login._is_auth_page_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/log-in",
        "https://evilopenai.com/log-in",
        "https://notchatgpt.com/log-in",
        "https://auth.openai.com.evil.example/log-in",
        "https://login.openai.com.evil.example/log-in",
        "https://openai.com.co/log-in",
        "https://user@auth.openai.com/log-in",
        "https://user@login.openai.com/log-in",
        "https://auth.openai.com:8443/log-in",
        "https://login.openai.com:8443/log-in",
        "http://auth.openai.com/log-in",
        "http://localhost:1456/auth/callback",
        "http://localhost:1455/other",
        "ftp://auth.openai.com/log-in",
    ],
)
def test_is_auth_page_url_rejects_other_pages(url):
    assert not chatgpt_login._is_auth_page_url(url)


@pytest.mark.parametrize(
    "hostname,expected",
    [
        ("openai.com", True),
        ("chatgpt.com", True),
        ("auth.openai.com", True),
        ("login.openai.com", True),
        ("auth.chat.openai.com", True),
        ("www.chatgpt.com", True),
        ("evilopenai.com", False),
        ("notchatgpt.com", False),
        ("login.openai.com.evil.example", False),
        ("openai.com.co", False),
        ("openai.com.evil.example", False),
        (None, False),
        ("", False),
    ],
)
def test_is_auth_host_uses_dot_boundary(hostname, expected):
    assert chatgpt_login._is_auth_host(hostname) is expected


def test_find_auth_page_does_not_fall_back_to_the_last_page():
    last_page = types.SimpleNamespace(url="https://evil.example.com/log-in")
    browser = types.SimpleNamespace(
        contexts=[types.SimpleNamespace(pages=[last_page])]
    )
    assert chatgpt_login._find_auth_page(browser) is None


def test_debug_text_redacts_credentials_and_authorization_query(monkeypatch):
    monkeypatch.setenv("OPENAI_PASSWORD", "private-password")
    result = chatgpt_login._redact_debug_text(
        "private-password user@example.com https://auth.openai.com/?code=private-code"
    )
    assert "private-password" not in result
    assert "user@example.com" not in result
    assert "private-code" not in result
    assert "[redacted]" in result


def test_headless_selection_defaults_to_no_display(monkeypatch):
    monkeypatch.delenv("CHATGPT_HEADLESS", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert chatgpt_login._is_headless()

    monkeypatch.setenv("DISPLAY", ":99")
    assert not chatgpt_login._is_headless()
    monkeypatch.setenv("CHATGPT_HEADLESS", "true")
    assert chatgpt_login._is_headless()


def test_browser_startup_diagnostic_is_actionable_and_redacted(monkeypatch):
    monkeypatch.setenv("OPENAI_PASSWORD", "secret-password")
    diagnostic = chatgpt_login._browser_startup_error(
        RuntimeError("secret-password failed to connect"), True
    )
    assert "Browser startup failed" in diagnostic
    assert "headless=True" in diagnostic
    assert "secret-password" not in diagnostic
    assert "playwright install --with-deps chrome" in diagnostic


def test_launch_browser_uses_chrome_channel_only():
    source = Path(chatgpt_login.__file__).read_text(encoding="utf-8")
    launch = source[source.index("def _launch_browser") : source.index("def _credential")]
    assert 'channel="chrome"' in launch
    assert "except Exception" in launch


def test_credential_aliases(monkeypatch):
    monkeypatch.delenv("OPENAI_USERNAME", raising=False)
    monkeypatch.setenv("CHATGPT_EMAIL", "chatgpt@example.com")
    monkeypatch.delenv("OPENAI_PASSWORD", raising=False)
    monkeypatch.setenv("CHATGPT_PASSWORD", "password")
    monkeypatch.delenv("OPENAI_2FA_KEY", raising=False)
    monkeypatch.setenv("CHATGPT_TOTP_KEY", "totp")
    assert chatgpt_login._credential("OPENAI_USERNAME", "CHATGPT_EMAIL") == "chatgpt@example.com"
    assert chatgpt_login._credential("OPENAI_PASSWORD", "CHATGPT_PASSWORD") == "password"
    assert chatgpt_login._credential("OPENAI_2FA_KEY", "CHATGPT_2FA_KEY", "CHATGPT_TOTP_KEY") == "totp"


def test_chatgpt_credentials_take_precedence(monkeypatch):
    monkeypatch.setenv("OPENAI_USERNAME", "openai@example.com")
    monkeypatch.setenv("CHATGPT_EMAIL", "chatgpt@example.com")
    monkeypatch.setenv("OPENAI_PASSWORD", "openai-password")
    monkeypatch.setenv("CHATGPT_PASSWORD", "chatgpt-password")
    monkeypatch.setenv("OPENAI_2FA_KEY", "openai-key")
    monkeypatch.setenv("CHATGPT_2FA_KEY", "chatgpt-key")
    monkeypatch.setenv("CHATGPT_TOTP_KEY", "chatgpt-totp")
    assert chatgpt_login._credential("CHATGPT_EMAIL", "OPENAI_USERNAME") == "chatgpt@example.com"
    assert chatgpt_login._credential("CHATGPT_PASSWORD", "OPENAI_PASSWORD") == "chatgpt-password"
    assert chatgpt_login._credential("CHATGPT_TOTP_KEY", "CHATGPT_2FA_KEY", "OPENAI_2FA_KEY") == "chatgpt-totp"


def test_stop_removes_stale_login_state(tmp_path, monkeypatch, capsys):
    state_file = tmp_path / "state.json"
    state_file.write_text("{}")
    monkeypatch.setattr(chatgpt_login, "STATE_FILE", state_file)
    assert chatgpt_login.cmd_stop() == 0
    assert not state_file.exists()
    assert "No active ChatGPT login session" in capsys.readouterr().out


def test_debug_screenshot_skips_unusually_long_page_text(tmp_path, monkeypatch):
    class Page:
        url = "https://auth.openai.com/sign-in"

        def title(self):
            return "Sign in"

        def inner_text(self, selector):
            return "x" * 1201

        def evaluate(self, script):
            raise AssertionError("screenshot should be skipped")

    monkeypatch.setenv("CHATGPT_DEBUG_DIR", str(tmp_path))
    chatgpt_login._capture_debug(Page(), "browser", "authorize", "blocked")
    report = json.loads((tmp_path / "browser-authorize.json").read_text())
    assert report["screenshot_skipped"] == "page text exceeds safe capture limit"
    assert not (tmp_path / "browser-authorize.png").exists()


def test_build_auth_json_rejects_empty_access():
    with pytest.raises(ValueError):
        chatgpt_login.build_auth_json("", "ref", 1)


def test_build_auth_json_rejects_empty_refresh():
    with pytest.raises(ValueError):
        chatgpt_login.build_auth_json("acc", "", 1)


def test_build_auth_json_rejects_non_int_expires():
    with pytest.raises(ValueError):
        chatgpt_login.build_auth_json("acc", "ref", "123")
    with pytest.raises(ValueError):
        chatgpt_login.build_auth_json("acc", "ref", 12.3)


def test_write_auth_file_explicit_path(tmp_path):
    dest = tmp_path / "nested" / "dir" / "auth.json"
    auth = chatgpt_login.build_auth_json("a", "r", 999)
    assert chatgpt_login.write_auth_file(auth, dest) == dest
    assert dest.parent.is_dir()
    assert json.loads(dest.read_text(encoding="utf-8")) == auth


def test_write_auth_file_default_path(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    auth = chatgpt_login.build_auth_json("a", "r", 999)
    dest = chatgpt_login.write_auth_file(auth)
    assert dest == tmp_path / ".local" / "share" / "opencode" / "auth.json"
    assert json.loads(dest.read_text(encoding="utf-8")) == auth


_CLOUDFLARE_BODY = """
<html><head><title>Just a moment...</title></head>
<body>
  <h1>Performing security verification</h1>
  <p>This website uses a security service to protect itself from malicious bots.</p>
  <p>Ray ID: a4acbfc91ba5646a</p>
</body></html>
"""


class _FakeLocator:
    @property
    def first(self):
        return self

    def is_visible(self, timeout=0):
        return False


class _FakePage:
    def __init__(self, content, title="", url="https://auth.openai.com/log-in"):
        self._content = content
        self._title = title
        self.url = url

    def content(self):
        return self._content

    def inner_text(self, selector):
        return self._content

    def title(self):
        return self._title

    def locator(self, selector):
        return _FakeLocator()


def test_has_blocking_screen_detects_cloudflare_interstitial():
    assert chatgpt_login._has_blocking_screen(_FakePage(_CLOUDFLARE_BODY)) == (
        "cloudflare challenge detected: just a moment"
    )


def test_has_blocking_screen_returns_none_for_normal_page():
    page = _FakePage("<html><body><h1>Sign in</h1></body></html>")
    assert chatgpt_login._has_blocking_screen(page) is None


class _FakeTime:
    def __init__(self, start=0.0):
        self._now = start
        self.sleeps = []

    def monotonic(self):
        return self._now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._now += seconds


def test_email_step_types_slowly_and_pauses_before_submit(monkeypatch):
    fake_time = _FakeTime()
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    page = _FillPage()
    assert chatgpt_login._do_email_step(page, "user@example.com")
    assert page.locator_instance.typed == [("user@example.com", 200)]
    assert fake_time.sleeps == [2.0]


def test_password_step_pauses_and_waits_for_post_submit_blocking(monkeypatch):
    fake_time = _FakeTime()
    waits = []
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    monkeypatch.setattr(
        chatgpt_login,
        "_wait_for_blocking_clear",
        lambda page, timeout_s: waits.append(timeout_s),
    )
    page = _FillPage()
    assert chatgpt_login._do_password_step(page, "hunter2")
    assert page.locator_instance.typed == [("hunter2", 200)]
    assert fake_time.sleeps == [4.0, 8.0]
    assert waits == [30]


def test_password_step_skips_post_submit_pause_when_click_fails(monkeypatch):
    fake_time = _FakeTime()
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    monkeypatch.setattr(chatgpt_login, "_click_first_visible", lambda *args, **kwargs: False)
    page = _FillPage()
    assert not chatgpt_login._do_password_step(page, "hunter2")
    assert fake_time.sleeps == [4.0]


def test_wait_for_blocking_clear_defaults_to_90s():
    signature = inspect.signature(chatgpt_login._wait_for_blocking_clear)
    assert signature.parameters["timeout_s"].default == 90


def test_wait_for_blocking_clear_polls_blocked_page_with_5s_sleeps(monkeypatch):
    fake_time = _FakeTime()
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    blocked = chatgpt_login._wait_for_blocking_clear(_FakePage(_CLOUDFLARE_BODY))
    assert blocked == "cloudflare challenge detected: just a moment"
    assert fake_time.sleeps == [5.0] * 18


def test_wait_for_blocking_clear_returns_none_immediately_for_clean_page(monkeypatch):
    fake_time = _FakeTime()
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    page = _FakePage("<html><body><h1>Sign in</h1></body></html>")
    assert chatgpt_login._wait_for_blocking_clear(page) is None
    assert fake_time.sleeps == []


def test_start_keeps_browser_session_alive_when_authorize_page_is_blocked(monkeypatch, tmp_path, capsys):
    class _Socket:
        def bind(self, address):
            pass

        def close(self):
            pass

    class _Page:
        url = "https://auth.openai.com/oauth/authorize"

        def on(self, *args):
            pass

        def goto(self, *args, **kwargs):
            pass

        def title(self):
            return "Just a moment..."

    class _Browser:
        closed = False

        def new_context(self, **kwargs):
            return types.SimpleNamespace(new_page=lambda: page)

        def close(self):
            self.closed = True

    class _Callback:
        closed = False

        def __init__(self, state):
            self.error = None
            self.code = None

        def start(self):
            pass

        def close(self):
            self.closed = True

    page = _Page()
    browser = _Browser()
    callback = _Callback("state")
    fake_time = _FakeTime()
    monkeypatch.setattr(chatgpt_login.socket, "socket", lambda *args: _Socket())
    monkeypatch.setattr(chatgpt_login, "_CallbackServer", lambda state: callback)
    monkeypatch.setattr(chatgpt_login, "_write_state", lambda data: None)
    monkeypatch.setattr(chatgpt_login, "_watch_page_errors", lambda page: [])
    monkeypatch.setattr(chatgpt_login, "_capture_debug", lambda *args: None)
    monkeypatch.setattr(chatgpt_login, "_has_blocking_screen", lambda page: "cloudflare challenge")
    monkeypatch.setattr(
        chatgpt_login,
        "_wait_for_blocking_clear",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("startup must not wait out the challenge")),
    )
    monkeypatch.setattr(chatgpt_login, "_launch_browser", lambda *args, **kwargs: browser)
    monkeypatch.setattr(chatgpt_login.signal, "signal", lambda *args: None)

    def sleep(seconds):
        assert not browser.closed
        chatgpt_login._STOP_REQUESTED = True

    fake_time.sleep = sleep
    monkeypatch.setattr(chatgpt_login, "time", fake_time)
    monkeypatch.setattr(chatgpt_login, "STATE_FILE", tmp_path / "state.json")

    import playwright.sync_api

    class _SyncPlaywright:
        chromium = types.SimpleNamespace(launch=lambda **kwargs: browser)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: _SyncPlaywright())
    monkeypatch.setattr(chatgpt_login, "_STOP_REQUESTED", False)

    assert chatgpt_login.cmd_start() == 1
    assert browser.closed
    assert callback.closed
    stderr = capsys.readouterr().err
    assert "Login blocked: cloudflare challenge" in stderr
    assert "recovery agent" in stderr
    assert "playwright-cli attach" not in stderr


class _RecordingLocator:
    def __init__(self):
        self.fills = []
        self.typed = []
        self.clicks = []

    @property
    def first(self):
        return self

    def is_visible(self, timeout=0):
        return True

    def fill(self, value):
        self.fills.append(value)

    def press_sequentially(self, value, delay=None):
        self.typed.append((value, delay))

    def click(self):
        self.clicks.append(True)


class _FillPage:
    def __init__(self):
        self.locator_instance = _RecordingLocator()

    def locator(self, selector):
        return self.locator_instance


def test_fill_first_visible_with_delay_clears_then_types_full_value():
    page = _FillPage()
    assert chatgpt_login._fill_first_visible(
        page, ['input[type="email"]'], "user@example.com", delay_ms=50
    )
    assert page.locator_instance.fills == [""]
    assert page.locator_instance.typed == [("user@example.com", 50)]


def test_fill_first_visible_without_delay_uses_plain_fill():
    page = _FillPage()
    assert chatgpt_login._fill_first_visible(page, ['input[type="email"]'], "user@example.com")
    assert page.locator_instance.fills == ["user@example.com"]
    assert page.locator_instance.typed == []


def test_refresh_workflow_does_not_persist_checkout_credentials():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    checkout = workflow[
        workflow.index("uses: actions/checkout") : workflow.index("astral-sh/setup-uv")
    ]
    assert "persist-credentials: false" in checkout


def test_primitives_fallback_fences_startup_stderr():
    helper = (Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")).read_text(encoding="utf-8")
    block = helper[
        helper.index("Primitive login startup failed") : helper.index(
            "Primitive login reported invalid status"
        )
    ]
    assert block.index("::stop-commands::") < block.index('cat "$stderr_file" >&2')
    assert block.index('cat "$stderr_file" >&2') < block.index("printf '::%s::")


def test_refresh_workflow_suppresses_failed_auth_output_and_masks_stored_auth():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    browser = workflow[
        workflow.index("- name: Browser login (fallback)") : workflow.index(
            "- name: Agent-usable primitives fallback"
        )
    ]
    assert 'cat "$RUNNER_TEMP/auth.json" >&2' not in browser
    assert 'cat "$RUNNER_TEMP/chatgpt-login.stderr" >&2' not in browser
    assert "Browser login failed; authentication output suppressed." in browser
    assert 'exit "$status"' in browser

    for step in ("Set secret (refreshed token)", "Browser login (fallback)"):
        start = workflow.index(f"- name: {step}")
        end = workflow.find("\n      - name:", start + 1)
        block = workflow[start : end if end >= 0 else len(workflow)]
        assert 'printf \'::add-mask::%s\\n\' "$auth_json"' in block
        assert 'gh secret set OPENCODE_AUTH_JSON' in block


@pytest.mark.parametrize("invalid_value", [None, 123, {}, ""])
@pytest.mark.parametrize("token_name", ["access", "refresh"])
def test_refresh_workflow_rejects_nonempty_string_tokens_before_storage(invalid_value, token_name):
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    validation = (
        '.openai.type == "oauth" and (.openai.access | type == "string" and length > 0) '
        'and (.openai.refresh | type == "string" and length > 0) '
        'and (.openai.expires | type == "number" and . == floor and . > 0)'
    )
    assert workflow.count(validation) == 3
    pre_storage = workflow[: workflow.index("- name: Require refreshed authentication")]
    assert pre_storage.count(validation) == 2
    assert '.openai.access != ""' not in workflow
    assert '.openai.refresh != ""' not in workflow

    auth = {
        "openai": {"type": "oauth", "access": "access", "refresh": "refresh", "expires": 123}
    }
    auth["openai"][token_name] = invalid_value
    result = subprocess.run(
        ["jq", "-e", validation],
        input=json.dumps(auth),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0


def test_primitives_fallback_uses_explicit_recovery_environment_allowlist():
    helper = (Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")).read_text(encoding="utf-8")
    assert "env -i" in helper
    assert "OPENROUTER_API_KEY" in helper
    assert "CHATGPT_EMAIL" not in helper[helper.index("run_agent_with_deadline()") : helper.index("if ! capture_snapshot")]


def test_primitives_fallback_observes_retries_and_validates_login_output():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    primitives = workflow[
        workflow.index("- name: Agent-usable primitives fallback") :
    ]
    helper = (Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")).read_text(encoding="utf-8")
    assert "if: ${{ !cancelled() && (inputs.force_primitives || steps.browser-login.outcome == 'failure') }}" in primitives
    assert "scripts/chatgpt-login-primitives-fallback.sh" in primitives
    assert "Install isolated OpenCode recovery agent" in workflow
    assert "npm install --global opencode-ai@1.18.32" in workflow
    assert "uses: ./.github/actions/setup-opencode" not in workflow
    assert "scripts/chatgpt-login.py start >" in helper
    assert 'CHATGPT_HEADLESS: "true"' in primitives
    assert "credentials are not configured" in helper
    assert "Primitive login startup failed; safe diagnostics:" in helper
    assert 'cat "$stderr_file" >&2' in helper
    assert "Primitive login step failed with status" in helper
    assert "while ((SECONDS < login_deadline))" in helper
    assert "login_deadline=$((SECONDS + login_timeout))" in helper
    assert "if ! status_json=$(uv run scripts/chatgpt-login.py status); then" in helper
    assert "scripts/chatgpt-login.py step) || step_status=$?" in helper
    assert "Primitive login timed out" in helper
    assert "Primitive login reported invalid status" in helper
    assert "jq -r '.blocking // empty'" in helper
    assert 'jq -e \'.openai.type == "oauth"' in helper
    assert 'gh secret set OPENCODE_AUTH_JSON' in helper
    assert "scripts/chatgpt-login.py status || true" not in helper
    assert "scripts/chatgpt-login.py step || true" not in helper
    assert "operations=snapshot|click|hover|check|uncheck|fill|type|fill_secret|type_secret|otp|select|goto|press|reload|go-back|go-forward|status|step" in helper
    assert "redact_snapshot()" in helper
    assert "type\\ (e[0-9]+)" in helper
    assert "\\ (email|password)$" in helper
    assert "https://(([A-Za-z0-9-]+\\.)*(openai|chatgpt)\\.com)" in helper
    assert '.openai.expires | type == "number" and . == floor and . > 0' in helper
    for name in (
        "ACTIONS_RUNTIME_TOKEN",
        "GITHUB_ENV",
        "GITHUB_OUTPUT",
        "GITHUB_PATH",
        "GITHUB_STATE",
        "GITHUB_STEP_SUMMARY",
    ):
        assert f'"{name}' not in helper[helper.index("run_agent_with_deadline()") : helper.index("if ! capture_snapshot")]
    assert 'env -i' in helper
    assert 'RUNNER_TEMP="${RUNNER_TEMP:-}"' in helper
    assert 'command_timeout="${PLAYWRIGHT_COMMAND_TIMEOUT_SECONDS:-20}"' in helper
    assert 'agent_timeout="${PLAYWRIGHT_AGENT_TIMEOUT_SECONDS:-120}"' in helper
    assert 'agent_provider="${PLAYWRIGHT_AGENT_PROVIDER:-openrouter}"' in helper
    assert 'agent_model="${PLAYWRIGHT_AGENT_MODEL:-openai/gpt-4o-mini}"' in helper
    assert 'agent_model" =~ ^[A-Za-z0-9._:/-]+$' in helper
    assert 'agent_base_url="${PLAYWRIGHT_AGENT_BASE_URL:-https://openrouter.ai/api/v1}"' in helper
    assert 'agent_api_key_env="${PLAYWRIGHT_AGENT_API_KEY_ENV:-OPENROUTER_API_KEY}"' in helper
    assert "PLAYWRIGHT_AGENT_PROVIDER: openrouter" in primitives
    assert "PLAYWRIGHT_AGENT_MODEL: openai/gpt-4o-mini" in primitives
    assert "PLAYWRIGHT_AGENT_BASE_URL: https://openrouter.ai/api/v1" in primitives
    assert "PLAYWRIGHT_AGENT_API_KEY_ENV: OPENROUTER_API_KEY" in primitives
    assert "opencode --pure run --auto --print-logs --log-level ERROR --model" in helper
    assert 'cd "$opencode_workdir"' in helper
    assert 'XDG_CONFIG_HOME="$opencode_config"' in helper
    assert 'XDG_DATA_HOME="$opencode_data"' in helper
    assert 'XDG_CACHE_HOME="$opencode_cache"' in helper
    assert 'HOME="$opencode_root/home"' in helper
    assert "chatgpt-login-recovery.agent.log" in helper
    assert "ai_apicallerror|ai_retryerror|usage\\ limit" in helper


def test_workflow_human_comment_filters_use_authenticated_actor():
    root = Path(__file__).parents[1]
    for name in (".github/workflows/opencode.yml", ".github/workflows/hourly-issue.yml"):
        workflow = (root / name).read_text(encoding="utf-8")
        assert "authenticated_actor=\"$(gh api user --jq '.login'" in workflow
        assert "--arg agent_login \"$authenticated_actor\"" in workflow
        assert workflow.count("($agent_login | length) > 0 and .author.login != $agent_login") >= 1
        assert 'author.login != "bacluc-agent"' not in workflow


def test_workflow_actor_lookup_failure_does_not_classify_comments_as_human():
    comments = {"comments": [{"author": {"login": "bacluc-agent"}, "createdAt": "2026-01-01T00:00:00Z"}]}
    expression = '[.comments[] | select(($agent_login | length) > 0 and .author.login != $agent_login)] | max_by(.createdAt) | .createdAt // "none"'
    result = subprocess.run(
        ["jq", "-r", "--arg", "agent_login", "", expression],
        input=json.dumps(comments),
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == "none"


def test_workflow_actor_lookup_failure_does_not_classify_reply_bodies_as_human():
    root = Path(__file__).parents[1]
    expression = '[.comments[] | select(($agent_login | length) > 0 and .author.login != $agent_login)] | max_by(.createdAt) | .body // empty'
    workflow = (root / ".github/workflows/opencode.yml").read_text(encoding="utf-8")
    assert expression in workflow

    comments = {"comments": [{"author": {"login": "bacluc-agent"}, "createdAt": "2026-01-01T00:00:00Z", "body": "bot"}]}
    result = subprocess.run(
        ["jq", "-r", "--arg", "agent_login", "", expression],
        input=json.dumps(comments),
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.strip() == ""


def test_primitives_fallback_steps_after_a_blocking_status():
    helper = (Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")).read_text(encoding="utf-8")
    assert "blocking_recovery_attempted" not in helper
    blocking_start = helper.index("if [[ -n \"$(jq -r '.blocking // empty' <<< \"$status_json\")\" ]]; then")
    blocking_end = helper.index("continue", blocking_start)
    assert "recovery_attempted=true" in helper[blocking_start:blocking_end]
    assert "sleep 5" in helper[blocking_start:blocking_end]
    step_start = helper.index("step_json=$(uv run scripts/chatgpt-login.py step) || step_status=$?")
    step_end = helper.index("sleep 5", step_start)
    step_block = helper[step_start:step_end]
    assert "step_status == 1 || step_status == 2" in step_block
    assert "recovery_attempted=true" in step_block
    assert "if ! recover_blocking_login; then" in step_block
    assert "Primitive login could not progress after Playwright recovery" in helper
    assert "no_progress_count=0" in helper
    assert "no_progress_limit=3" in helper
    assert "Primitive login made no progress; invoking Playwright recovery agent" in helper
    assert "Primitive login made no progress after Playwright recovery" in helper
    assert "recovery agent" in chatgpt_login.__doc__
    assert "playwright-cli attach" not in chatgpt_login.__doc__


_OPENAI_ERROR_BODY = "<html><body><h1>Oops, an error occurred!</h1></body></html>"


def test_refresh_workflow_uses_opencode_v1_auth_and_validates_before_storing():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    refresh = workflow[
        workflow.index("- name: Try token refresh (no browser)") : workflow.index(
            "- name: Validate refreshed token with opencode"
        )
    ]
    validate = workflow[
        workflow.index("- name: Validate refreshed token with opencode") : workflow.index(
            "- name: Set secret (refreshed token)"
        )
    ]
    store = workflow[
        workflow.index("- name: Set secret (refreshed token)") : workflow.index(
            "- name: Browser login (fallback)"
        )
    ]
    assert "OPENCODE_AUTH_CONTENT: ${{ secrets.OPENCODE_AUTH_JSON }}" in refresh
    assert "scripts/refresh-token.py" in refresh
    # The exact opencode-ai version is managed by renovate, so only assert
    # that the validate step installs opencode before validating the token.
    assert "npm install --global opencode-ai@" in validate
    assert "--model openai/gpt-5.6-luna" in validate
    assert "steps.validate.outcome == 'success'" in store
    assert "!cancelled() && !inputs.force_primitives && (steps.refresh.outputs.refreshed != 'true' || steps.validate.outcome != 'success')" in workflow
    assert "CHATGPT_REFRESH_TOKEN" not in workflow
    assert 'CHATGPT_EMAIL: ${{ secrets.CHATGPT_EMAIL || secrets.OPENAI_USERNAME }}' in workflow
    assert 'CHATGPT_HEADLESS: "true"' in workflow
    assert "Require refreshed authentication" in workflow
    assert '.openai.type == "oauth"' in workflow


def test_force_primitives_input_gates_the_refresh_step():
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/refresh-chatgpt-auth.yml"
    ).read_text(encoding="utf-8")
    assert "force_primitives:" in workflow
    refresh = workflow[
        workflow.index("- name: Try token refresh (no browser)") : workflow.index(
            "- name: Browser login (fallback)"
        )
    ]
    assert "if: ${{ !inputs.force_primitives }}" in refresh


def test_has_blocking_screen_detects_openai_error_page():
    assert chatgpt_login._has_blocking_screen(_FakePage(_OPENAI_ERROR_BODY)) == (
        "openai error page detected"
    )


def _stub_browser(monkeypatch, page):
    import playwright.sync_api

    class _FakeChromium:
        def connect_over_cdp(self, *args, **kwargs):
            return types.SimpleNamespace(contexts=[types.SimpleNamespace(pages=[page])])

    class _FakePlaywright:
        chromium = _FakeChromium()

    class _FakeSyncPlaywright:
        def __enter__(self):
            return _FakePlaywright()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        playwright.sync_api, "sync_playwright", lambda: _FakeSyncPlaywright()
    )


def _stub_auth_env(monkeypatch):
    monkeypatch.setattr(
        chatgpt_login, "_read_state", lambda: {"code": None, "cdp_port": 9222}
    )
    monkeypatch.setenv("OPENAI_USERNAME", "user@example.com")
    monkeypatch.setenv("OPENAI_PASSWORD", "hunter2")


def test_cmd_status_reports_the_openai_error_page_as_blocking(monkeypatch, capsys):
    _stub_browser(monkeypatch, _FakePage(_OPENAI_ERROR_BODY))
    _stub_auth_env(monkeypatch)
    assert chatgpt_login.cmd_status() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["blocking"] == "openai error page detected"
    assert payload["step"] == "email"


def test_cmd_status_emits_blocking_payload_when_no_auth_page_is_found(monkeypatch, capsys):
    _stub_browser(monkeypatch, _FakePage("<html></html>"))
    _stub_auth_env(monkeypatch)
    monkeypatch.setattr(chatgpt_login, "_find_auth_page", lambda browser: None)
    assert chatgpt_login.cmd_status() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["step"] == "unknown"
    assert payload["blocking"] == "no allowlisted auth page; agent recovery required"
    assert payload["code_ready"] is False
    assert "error" not in payload


def test_cmd_step_emits_blocking_status_json_on_the_openai_error_page(monkeypatch, capsys):
    _stub_browser(monkeypatch, _FakePage(_OPENAI_ERROR_BODY))
    _stub_auth_env(monkeypatch)
    monkeypatch.setattr(chatgpt_login, "time", _FakeTime())
    assert chatgpt_login.cmd_step() == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["blocking"] == "openai error page detected"


def test_cmd_step_emits_status_json_when_a_step_makes_no_progress(monkeypatch, capsys):
    _stub_browser(monkeypatch, _FakePage("<html><body><h1>Sign in</h1></body></html>"))
    _stub_auth_env(monkeypatch)
    monkeypatch.setattr(chatgpt_login, "_do_current_step", lambda *a, **k: False)
    assert chatgpt_login.cmd_step() == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["step"] == "email"
    assert payload["code_ready"] is False
    assert "no progress at step email" in captured.err
    assert "recovery agent" in captured.err
    assert "playwright-cli attach" not in captured.err


def test_full_login_retries_the_password_error_page_before_treating_it_as_blocking():
    source = Path(chatgpt_login.__file__).read_text(encoding="utf-8")
    full_login = source[source.index("def _full_login") : source.index("def main")]
    assert full_login.index("OpenAI error page after password submit") < full_login.index(
        "Login blocked after password"
    )


def test_primitives_fallback_recovers_or_fails_closed_and_cleans_up(tmp_path):
    helper = Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv").write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
printf '%s\\n' "${3:-}" >> "$RUNNER_TEMP/uv-calls"
case "${3:-}" in
  -c)
    printf '%s\\n' '123456'
    ;;
  start)
    trap 'touch "$RUNNER_TEMP/stopped"; exit 143' TERM INT
    if [[ "$FAKE_MODE" == success || "$FAKE_MODE" == recovered || "$FAKE_MODE" == step-failure || "$FAKE_MODE" == status-step || "$FAKE_MODE" == broadened-commands || "$FAKE_MODE" == custom-command || "$FAKE_MODE" == silent-stall ]]; then
      printf '%s\\n' '{"openai":{"type":"oauth","access":"test-access","refresh":"test-refresh","expires":123}}'
    elif [[ "$FAKE_MODE" == float-expires ]]; then
      printf '%s\\n' '{"openai":{"type":"oauth","access":"test-access","refresh":"test-refresh","expires":123.5}}'
    elif [[ "$FAKE_MODE" == invalid-output ]]; then
      printf '%s\\n' '{"openai":{"type":"oauth","access":"","refresh":"blocked-refresh","expires":123}}'
    else
      printf '%s\\n' '{"openai":{"type":"oauth","access":"blocked-access","refresh":"blocked-refresh","expires":123}}'
    fi
    while [[ ! -e "$RUNNER_TEMP/release-start" ]]; do sleep 0.01; done
    if [[ "$FAKE_MODE" == blocked ]]; then
      while [[ ! -e "$RUNNER_TEMP/stopped" ]]; do sleep 0.01; done
      exit 1
    fi
    ;;
  status)
    if [[ "$FAKE_MODE" == success || "$FAKE_MODE" == invalid-output || "$FAKE_MODE" == float-expires ]]; then
      touch "$RUNNER_TEMP/release-start"
      printf '%s\\n' '{"step":"done","blocking":null,"code_ready":true}'
    elif [[ "$FAKE_MODE" =~ ^(recovered|detach-failure|handoff-write-failure|agent-timeout-retry|slow-command|step-failure|status-step|broadened-commands|custom-command)$ ]] && [[ -e "$RUNNER_TEMP/recovered" ]]; then
      touch "$RUNNER_TEMP/release-start"
      printf '%s\\n' '{"step":"done","blocking":null,"code_ready":true}'
    elif [[ "$FAKE_MODE" == status-step ]]; then
      printf '%s\\n' '{"step":"email","blocking":null,"code_ready":false}'
    elif [[ "$FAKE_MODE" =~ ^(step-failure|broadened-commands|custom-command)$ ]]; then
      printf '%s\\n' '{"step":"email","blocking":null,"code_ready":false}'
    elif [[ "$FAKE_MODE" == silent-stall ]]; then
      if [[ -e "$RUNNER_TEMP/recovered" ]]; then
        touch "$RUNNER_TEMP/release-start"
        printf '%s\\n' '{"step":"done","blocking":null,"code_ready":true}'
      else
        printf '%s\\n' '{"step":"email","blocking":null,"code_ready":false}'
      fi
    elif [[ "$FAKE_MODE" == changing-snapshot ]]; then
      touch "$RUNNER_TEMP/release-start"
      count_file="$RUNNER_TEMP/status-count"
      count=0
      [[ -f "$count_file" ]] && count=$(<"$count_file")
      count=$((count + 1))
      printf '%s' "$count" > "$count_file"
      if (( count >= 3 )); then
        printf '%s\\n' '{"step":"done","blocking":null,"code_ready":true}'
      else
        printf '%s\\n' '{"step":"email","blocking":"challenge","code_ready":false}'
      fi
    elif [[ "$FAKE_MODE" == invalid-status ]]; then
      touch "$RUNNER_TEMP/release-start"
      printf '%s\\n' 'not-json'
    elif [[ "$FAKE_MODE" == off-domain ]]; then
      touch "$RUNNER_TEMP/release-start"
      printf '%s\\n' '{"step":"unknown","url":"","title":"","blocking":"no allowlisted auth page; agent recovery required","code_ready":false}'
    else
      touch "$RUNNER_TEMP/release-start"
      printf '%s\\n' '{"step":"email","blocking":"challenge","code_ready":false}'
    fi
    ;;
  step)
    printf '%s\\n' '{"step":"email","blocking":null,"code_ready":false}'
    if [[ "$FAKE_MODE" == status-step ]]; then touch "$RUNNER_TEMP/recovered"; exit 2; fi
    if [[ "$FAKE_MODE" =~ ^(step-failure|broadened-commands|custom-command)$ ]]; then exit 1; fi
    ;;
  stop)
    touch "$RUNNER_TEMP/stopped"
    rm -f "$RUNNER_TEMP/release-start"
    ;;
esac
""",
        encoding="utf-8",
    )
    (fake_bin / "uv").chmod(0o755)
    (fake_bin / "gh").write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
printf '%s\\n' "$*" > "$RUNNER_TEMP/gh-call"
""",
        encoding="utf-8",
    )
    (fake_bin / "gh").chmod(0o755)
    (fake_bin / "opencode").write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
[[ "$PWD" == "$RUNNER_TEMP/chatgpt-login-opencode/workdir" ]] || { touch "$RUNNER_TEMP/agent-wrong-workdir"; exit 1; }
[[ "$HOME" == "$RUNNER_TEMP/chatgpt-login-opencode/home" ]] || { touch "$RUNNER_TEMP/agent-shared-home"; exit 1; }
[[ "$XDG_CONFIG_HOME" == "$RUNNER_TEMP/chatgpt-login-opencode/config" ]] || { touch "$RUNNER_TEMP/agent-shared-config"; exit 1; }
[[ "$XDG_DATA_HOME" == "$RUNNER_TEMP/chatgpt-login-opencode/data" ]] || { touch "$RUNNER_TEMP/agent-shared-data"; exit 1; }
[[ "$XDG_CACHE_HOME" == "$RUNNER_TEMP/chatgpt-login-opencode/cache" ]] || { touch "$RUNNER_TEMP/agent-shared-cache"; exit 1; }
[[ ! -e "$XDG_CONFIG_HOME/opencode/plugins/incompatible.js" ]] || { touch "$RUNNER_TEMP/agent-incompatible-plugin"; exit 1; }
config=$(<"$XDG_CONFIG_HOME/opencode/opencode.json")
[[ "$config" == *'"openrouter"'* && "$config" == *'"baseURL": "https://openrouter.ai/api/v1"'* && "$config" == *'"apiKey": "{env:OPENROUTER_API_KEY}"'* && "$config" == *'"openai/gpt-4o-mini"'* ]] || { touch "$RUNNER_TEMP/agent-missing-provider-config"; exit 1; }
for name in ACTIONS_RUNTIME_TOKEN BACLUC_AGENT_GITHUB_TOKEN BRAVE_API_KEY CHATGPT_EMAIL CHATGPT_PASSWORD CHATGPT_TOTP_KEY CHATGPT_2FA_KEY GH_TOKEN GITHUB_ENV GITHUB_OUTPUT GITHUB_PATH GITHUB_STATE GITHUB_STEP_SUMMARY GITHUB_TOKEN OPENAI_2FA_KEY OPENAI_PASSWORD OPENAI_USERNAME OPENCODE_AUTH_CONTENT OPENCODE_GO_API_KEY OPENCODE_GO_2_API_KEY; do
  [[ -z "${!name:-}" ]] || { touch "$RUNNER_TEMP/agent-secret-env"; exit 1; }
done
[[ -n "${OPENROUTER_API_KEY:-}" ]] || { touch "$RUNNER_TEMP/missing-provider-env"; exit 1; }
if [[ "$FAKE_MODE" == agent-timeout-retry && ! -e "$RUNNER_TEMP/agent-retried" ]]; then
  touch "$RUNNER_TEMP/agent-retried"
  sleep 2
fi
if [[ "$FAKE_MODE" == deadline ]]; then
  sleep 2
fi
if [[ "$FAKE_MODE" == provider-error ]]; then
  printf '%s\\n' 'AI_APICallError: OpenCode Go usage limit reached for test@example.invalid test-password test-totp-key 123456' >&2
  exit 1
fi
if [[ "$FAKE_MODE" == recovered || "$FAKE_MODE" == detach-failure || "$FAKE_MODE" == handoff-write-failure || "$FAKE_MODE" == off-domain ]]; then
  snapshot=$(<"$RUNNER_TEMP/chatgpt-login-recovery.snapshot")
  [[ "$snapshot" == 'inspectable snapshot' ]] || exit 1
  touch "$RUNNER_TEMP/agent-read-snapshot"
  printf '%s\\n' 'snapshot' 'fill_secret e1 email' 'type_secret e2 password' 'otp e3' 'goto https://auth.openai.com/log-in' 'press Enter' 'click e4' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == changing-snapshot ]]; then
  cat "$RUNNER_TEMP/chatgpt-login-recovery.snapshot" >> "$RUNNER_TEMP/agent-snapshots"
  printf '%s\\n' 'snapshot' 'fill_secret e1 email' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == agent-timeout-retry && -e "$RUNNER_TEMP/agent-retried" ]]; then
  printf '%s\\n' 'fill_secret e1 email' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == slow-command ]]; then
  printf '%s\\n' 'click e1' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == status-step ]]; then
  printf '%s\\n' 'status' 'step' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == step-failure ]]; then
  snapshot=$(<"$RUNNER_TEMP/chatgpt-login-recovery.snapshot")
  [[ "$snapshot" == *'[redacted'* ]] || exit 1
  [[ "$snapshot" != *'test@example.invalid'* && "$snapshot" != *'123456'* && "$snapshot" != *'test-password'* ]] || exit 1
  touch "$RUNNER_TEMP/agent-read-snapshot"
  printf '%s\\n' 'fill_secret e1 email' 'otp e2' 'fill_secret e3 password' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == broadened-commands ]]; then
  printf '%s\\n' 'fill e1 hello world' 'type e1 typed text' 'select e2 option one' 'reload' 'go-back' 'go-forward' 'press Control+A' 'goto https://auth.openai.com/log-in?foo=bar#baz' 'click e3' > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
elif [[ "$FAKE_MODE" == custom-command ]]; then
  printf '%s\\n' "$FAKE_COMMAND" > "$RUNNER_TEMP/chatgpt-login-recovery.commands"
fi
""",
        encoding="utf-8",
    )
    (fake_bin / "opencode").chmod(0o755)
    (fake_bin / "playwright-cli").write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
call=''
for arg in "$@"; do call+="${arg}|"; done
call="${call%|}"
call="${call//test@example.invalid/[redacted]}"
call="${call//test-password/[redacted]}"
call="${call//123456/[redacted]}"
printf '%s\\n' "$call" >> "$RUNNER_TEMP/playwright-cli-calls"
if [[ "$FAKE_MODE" == attach-hang && "${2:-}" == attach ]]; then
  sleep 5
fi
if [[ "$FAKE_MODE" == cli-failure ]]; then
  printf '%s\\n' 'secret-password cli failure' >&2
  exit 1
fi
if [[ "$FAKE_MODE" == slow-command && "${2:-}" == click ]]; then
  sleep 2
  touch "$RUNNER_TEMP/recovered"
fi
if [[ "$FAKE_MODE" == snapshot-partial-failure && "${2:-}" == snapshot ]]; then
  printf '%s\\n' 'partial snapshot secret-password'
  exit 1
fi
if [[ "$FAKE_MODE" == snapshot-failure && "${2:-}" == snapshot ]]; then
  printf '%s\\n' 'secret-password snapshot failure' >&2
  exit 1
fi
if [[ "$FAKE_MODE" == recovered || "$FAKE_MODE" == detach-failure || "$FAKE_MODE" == detach-hang || "$FAKE_MODE" == handoff-write-failure || "$FAKE_MODE" == agent-timeout-retry || "$FAKE_MODE" == provider-error || "$FAKE_MODE" == global-deadline || "$FAKE_MODE" == status-step || "$FAKE_MODE" == off-domain || "$FAKE_MODE" == silent-stall ]] && [[ "${2:-}" == snapshot ]]; then
  touch "$RUNNER_TEMP/recovered"
  printf '%s\\n' 'inspectable snapshot'
fi
if [[ "$FAKE_MODE" == step-failure && "${2:-}" == snapshot ]]; then
  touch "$RUNNER_TEMP/recovered"
  printf '%s\\n' '- textbox "Email" [ref=e1]: test@example.invalid' '- textbox "Code" [ref=e2]: 123456' '- textbox "Password" [ref=e3]: test-password'
fi
if [[ "$FAKE_MODE" == broadened-commands || "$FAKE_MODE" == custom-command ]] && [[ "${2:-}" == snapshot ]]; then
  touch "$RUNNER_TEMP/recovered"
  printf '%s\\n' 'inspectable snapshot'
fi
if [[ "$FAKE_MODE" == changing-snapshot && "${2:-}" == snapshot ]]; then
  snapshot_count=0
  [[ -f "$RUNNER_TEMP/snapshot-count" ]] && snapshot_count=$(<"$RUNNER_TEMP/snapshot-count")
  snapshot_count=$((snapshot_count + 1))
  printf '%s' "$snapshot_count" > "$RUNNER_TEMP/snapshot-count"
  printf '%s\\n' "snapshot-$snapshot_count"
  (( snapshot_count > 1 )) && touch "$RUNNER_TEMP/recovered"
fi
if [[ "$FAKE_MODE" == agent-timeout-retry && "${2:-}" != snapshot ]]; then
  touch "$RUNNER_TEMP/recovered"
fi
if [[ "$FAKE_MODE" == changing-snapshot && "${2:-}" != snapshot ]]; then
  touch "$RUNNER_TEMP/recovered"
fi
if [[ "$FAKE_MODE" == detach-hang && "${2:-}" == detach ]]; then
  sleep 5
fi
if [[ "$FAKE_MODE" == detach-failure && "${2:-}" == detach ]]; then
  exit 1
fi
""",
        encoding="utf-8",
    )
    (fake_bin / "playwright-cli").chmod(0o755)

    shared_plugins = tmp_path / "shared-config" / "opencode" / "plugins"
    shared_plugins.mkdir(parents=True)
    (shared_plugins / "incompatible.js").write_text("plugin", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_REPOSITORY": "example/repository",
        "ACTIONS_RUNTIME_TOKEN": "test-actions-runtime-token",
        "BACLUC_AGENT_GITHUB_TOKEN": "test-token",
        "BRAVE_API_KEY": "test-brave-key",
        "GITHUB_ENV": "test-github-env",
        "GITHUB_OUTPUT": "test-github-output",
        "GITHUB_PATH": "test-github-path",
        "GITHUB_STATE": "test-github-state",
        "GITHUB_STEP_SUMMARY": "test-github-step-summary",
        "CHATGPT_EMAIL": "test@example.invalid",
        "CHATGPT_PASSWORD": "test-password",
        "CHATGPT_HEADLESS": "true",
        "CHATGPT_TOTP_KEY": "test-totp-key",
        "CHATGPT_2FA_KEY": "test-chatgpt-2fa-key",
        "GH_TOKEN": "test-gh-token",
        "GITHUB_TOKEN": "test-github-token",
        "OPENAI_2FA_KEY": "test-openai-2fa-key",
        "OPENAI_PASSWORD": "test-openai-password",
        "OPENAI_USERNAME": "openai@example.invalid",
        "OPENCODE_AUTH_CONTENT": "test-auth-content",
        "OPENCODE_GO_2_API_KEY": "test-api-key-2",
        "OPENROUTER_API_KEY": "test-openrouter-key",
        "XDG_CONFIG_HOME": str(tmp_path / "shared-config"),
        "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "5",
    }

    success = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "success"}, capture_output=True, text=True, timeout=10
    )
    assert success.returncode == 0
    assert "secret set OPENCODE_AUTH_JSON" in (tmp_path / "gh-call").read_text()
    assert "test-access" in (tmp_path / "auth.json").read_text()

    (tmp_path / "gh-call").unlink()
    recovered = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "recovered"}, capture_output=True, text=True, timeout=10
    )
    assert recovered.returncode == 0
    assert "test-access" in (tmp_path / "auth.json").read_text()
    assert (tmp_path / "agent-read-snapshot").exists()
    assert "Primitive login: browser start launched" in recovered.stderr
    assert "Playwright recovery: attached to login browser" in recovered.stderr
    assert "Playwright recovery: snapshot captured" in recovered.stderr
    assert "Playwright recovery: invoking agent attempt 1" in recovered.stderr
    assert "Playwright recovery command: fill_secret" in recovered.stderr
    assert not (tmp_path / "agent-secret-env").exists()
    snapshot = tmp_path / "chatgpt-login-recovery.snapshot"
    assert not snapshot.exists()
    assert (tmp_path / "playwright-cli-calls").read_text().splitlines() == [
        "-s=chatgpt-auth-recovery|attach|--cdp=http://127.0.0.1:9222",
        "-s=chatgpt-auth-recovery|snapshot",
        "-s=chatgpt-auth-recovery|snapshot",
        "-s=chatgpt-auth-recovery|fill|e1|[redacted]",
        "-s=chatgpt-auth-recovery|click|e2",
        "-s=chatgpt-auth-recovery|type|[redacted]",
        "-s=chatgpt-auth-recovery|fill|e3|[redacted]",
        "-s=chatgpt-auth-recovery|goto|https://auth.openai.com/log-in",
        "-s=chatgpt-auth-recovery|press|Enter",
        "-s=chatgpt-auth-recovery|click|e4",
        "-s=chatgpt-auth-recovery|detach",
    ]
    assert "Playwright handoff retained" not in recovered.stderr
    handoff = tmp_path / "chatgpt-login-recovery.handoff"
    assert not handoff.exists()

    started = time.monotonic()
    attach_hang = subprocess.run(
        ["bash", str(helper)],
        env={**env, "FAKE_MODE": "attach-hang", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "1"},
        capture_output=True,
        text=True,
        timeout=4,
    )
    assert attach_hang.returncode != 0
    assert time.monotonic() - started < 2
    assert (tmp_path / "stopped").exists()

    (tmp_path / "stopped").unlink()
    started = time.monotonic()
    detach_hang = subprocess.run(
        ["bash", str(helper)],
        env={**env, "FAKE_MODE": "detach-hang", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "1"},
        capture_output=True,
        text=True,
        timeout=4,
    )
    assert detach_hang.returncode != 0
    assert time.monotonic() - started < 2
    assert (tmp_path / "stopped").exists()
    assert not (tmp_path / "chatgpt-login-recovery.commands").exists()
    assert "reload" not in recovered.stderr.lower()

    (tmp_path / "playwright-cli-calls").unlink()
    (tmp_path / "recovered").unlink()
    detach_failure = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "detach-failure"}, capture_output=True, text=True, timeout=10
    )
    assert detach_failure.returncode != 0
    assert not snapshot.exists()
    assert not handoff.exists()

    (tmp_path / "playwright-cli-calls").unlink()
    (tmp_path / "recovered").unlink()
    handoff_failure_bin = tmp_path / "handoff-failure-bin"
    handoff_failure_bin.mkdir()
    (handoff_failure_bin / "mv").write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "${FAKE_MODE:-}" == handoff-write-failure && "${@: -1}" == *handoff* ]]; then
  exit 1
fi
exec /bin/mv "$@"
""",
        encoding="utf-8",
    )
    (handoff_failure_bin / "mv").chmod(0o755)
    handoff_failure = subprocess.run(
        ["bash", str(helper)],
        env={**env, "PATH": f"{handoff_failure_bin}:{env['PATH']}", "FAKE_MODE": "handoff-write-failure"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert handoff_failure.returncode != 0
    assert not snapshot.exists()
    assert not handoff.exists()

    (tmp_path / "playwright-cli-calls").unlink()
    snapshot_failure = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "snapshot-partial-failure"}, capture_output=True, text=True, timeout=10
    )
    assert snapshot_failure.returncode != 0
    assert "secret-password" not in snapshot_failure.stderr
    assert not snapshot.exists()
    assert not handoff.exists()
    assert (tmp_path / "playwright-cli-calls").read_text().splitlines() == [
        "-s=chatgpt-auth-recovery|attach|--cdp=http://127.0.0.1:9222",
        "-s=chatgpt-auth-recovery|snapshot",
        "-s=chatgpt-auth-recovery|detach",
    ]

    (tmp_path / "gh-call").unlink()
    (tmp_path / "playwright-cli-calls").unlink()
    blocked = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "blocked", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "5"}, capture_output=True, text=True, timeout=10
    )
    assert blocked.returncode != 0
    assert "Primitive login failed closed after Playwright recovery" in blocked.stderr
    assert (tmp_path / "stopped").exists()
    assert not (tmp_path / "gh-call").exists()
    assert (tmp_path / "playwright-cli-calls").read_text().splitlines() == [
        "-s=chatgpt-auth-recovery|attach|--cdp=http://127.0.0.1:9222",
        "-s=chatgpt-auth-recovery|snapshot",
        "-s=chatgpt-auth-recovery|detach",
    ]

    (tmp_path / "stopped").unlink()
    (tmp_path / "playwright-cli-calls").unlink()
    cli_failure = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "cli-failure"}, capture_output=True, text=True, timeout=10
    )
    assert cli_failure.returncode != 0
    assert (tmp_path / "stopped").exists()
    assert "secret-password" not in cli_failure.stderr
    assert (tmp_path / "playwright-cli-calls").read_text().splitlines() == [
        "-s=chatgpt-auth-recovery|attach|--cdp=http://127.0.0.1:9222",
    ]

    missing_credentials = dict(env)
    missing_credentials.pop("CHATGPT_EMAIL")
    missing_credentials.pop("CHATGPT_PASSWORD")
    missing_credentials.pop("OPENAI_USERNAME")
    missing_credentials.pop("OPENAI_PASSWORD")
    missing = subprocess.run(
        ["bash", str(helper)], env={**missing_credentials, "FAKE_MODE": "success"}, capture_output=True, text=True, timeout=10
    )
    assert missing.returncode != 0
    assert "credentials" in missing.stderr.lower()

    for invalid_config in (
        {"PLAYWRIGHT_AGENT_PROVIDER": "bad/provider"},
        {"PLAYWRIGHT_AGENT_MODEL": "bad model"},
        {"PLAYWRIGHT_AGENT_BASE_URL": "http://insecure.example"},
        {"PLAYWRIGHT_AGENT_API_KEY_ENV": "BAD-NAME"},
    ):
        invalid = subprocess.run(
            ["bash", str(helper)], env={**env, **invalid_config, "FAKE_MODE": "blocked", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "1"}, capture_output=True, text=True, timeout=10
        )
        assert invalid.returncode != 0
        assert "agent" in invalid.stderr.lower()

    for mode in ("invalid-status", "invalid-output", "float-expires"):
        invalid = subprocess.run(
            ["bash", str(helper)], env={**env, "FAKE_MODE": mode}, capture_output=True, text=True, timeout=10
        )
        assert invalid.returncode != 0
        assert not (tmp_path / "gh-call").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    step_failure = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "step-failure"}, capture_output=True, text=True, timeout=10
    )
    assert step_failure.returncode == 0
    assert (tmp_path / "agent-read-snapshot").exists()
    assert "secret set OPENCODE_AUTH_JSON" in (tmp_path / "gh-call").read_text()
    assert "test-access" in (tmp_path / "auth.json").read_text()
    assert not (tmp_path / "chatgpt-login-recovery.snapshot").exists()
    assert not (tmp_path / "agent-secret-env").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    status_step = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "status-step"}, capture_output=True, text=True, timeout=10
    )
    assert status_step.returncode == 0
    calls = (tmp_path / "uv-calls").read_text().splitlines() if (tmp_path / "uv-calls").exists() else []
    assert "status" in calls and "step" in calls
    assert "recoverable status 2" in status_step.stderr

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    off_domain = subprocess.run(
        ["bash", str(helper)],
        env={**env, "FAKE_MODE": "off-domain", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "5"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert off_domain.returncode != 0
    assert (tmp_path / "agent-read-snapshot").exists()
    assert "no allowlisted auth page" in off_domain.stderr

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    broadened = subprocess.run(
        ["bash", str(helper)], env={**env, "FAKE_MODE": "broadened-commands"}, capture_output=True, text=True, timeout=10
    )
    assert broadened.returncode == 0
    assert (tmp_path / "playwright-cli-calls").read_text().splitlines() == [
        "-s=chatgpt-auth-recovery|attach|--cdp=http://127.0.0.1:9222",
        "-s=chatgpt-auth-recovery|snapshot",
        "-s=chatgpt-auth-recovery|fill|e1|hello world",
        "-s=chatgpt-auth-recovery|click|e1",
        "-s=chatgpt-auth-recovery|type|typed text",
        "-s=chatgpt-auth-recovery|select|e2|option one",
        "-s=chatgpt-auth-recovery|reload",
        "-s=chatgpt-auth-recovery|go-back",
        "-s=chatgpt-auth-recovery|go-forward",
        "-s=chatgpt-auth-recovery|press|Control+A",
        "-s=chatgpt-auth-recovery|goto|https://auth.openai.com/log-in?foo=bar#baz",
        "-s=chatgpt-auth-recovery|click|e3",
        "-s=chatgpt-auth-recovery|detach",
    ]

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    custom_goto = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "custom-command",
            "FAKE_COMMAND": "goto https://login.openai.com/log-in?next=/mfa-challenge",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert custom_goto.returncode == 0
    assert "-s=chatgpt-auth-recovery|goto|https://login.openai.com/log-in?next=/mfa-challenge" in (
        tmp_path / "playwright-cli-calls"
    ).read_text().splitlines()
    assert "secret set OPENCODE_AUTH_JSON" in (tmp_path / "gh-call").read_text()

    for invalid_command in (
        "goto https://evil.example.com/log-in",
        "goto https://auth.openai.com.evil.example/log-in",
        "goto https://login.openai.com.evil.example/log-in",
        "goto https://evilopenai.com/log-in",
        "goto https://user@auth.openai.com/log-in",
        "goto https://user@login.openai.com/log-in",
        "goto https://auth.openai.com:443/log-in",
        "goto https://login.openai.com:8443/log-in",
        "fill_secret e1 email extra",
        "delete_everything",
    ):
        for path in tmp_path.iterdir():
            if path.is_file():
                path.unlink()
        rejected = subprocess.run(
            ["bash", str(helper)],
            env={**env, "FAKE_MODE": "custom-command", "FAKE_COMMAND": invalid_command},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert rejected.returncode != 0
        assert not (tmp_path / "gh-call").exists()
        calls = (tmp_path / "playwright-cli-calls").read_text().splitlines()
        assert calls[-1] == "-s=chatgpt-auth-recovery|detach"

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    changing = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "changing-snapshot",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "3",
            "PLAYWRIGHT_COMMAND_TIMEOUT_SECONDS": "1",
            "PLAYWRIGHT_AGENT_TIMEOUT_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert changing.returncode == 0
    assert (tmp_path / "agent-snapshots").read_text().splitlines() == ["snapshot-1"]
    assert int((tmp_path / "status-count").read_text()) >= 3

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    retry = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "agent-timeout-retry",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "5",
            "PLAYWRIGHT_AGENT_TIMEOUT_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert retry.returncode == 0
    assert (tmp_path / "agent-retried").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    deadline = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "deadline",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "1",
            "PLAYWRIGHT_AGENT_TIMEOUT_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert deadline.returncode != 0
    assert not (tmp_path / "gh-call").exists()
    assert all(
        "test-password" not in path.read_text(errors="replace")
        for path in tmp_path.rglob("*")
        if path.is_file() and fake_bin not in path.parents
    )

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    slow_command = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "slow-command",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "1",
            "PLAYWRIGHT_COMMAND_TIMEOUT_SECONDS": "2",
            "PLAYWRIGHT_AGENT_TIMEOUT_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert slow_command.returncode != 0
    assert not (tmp_path / "chatgpt-login-recovery.snapshot").exists()
    assert not (tmp_path / "chatgpt-login-recovery.handoff").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    started = time.monotonic()
    provider_error = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "provider-error",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "30",
            "PLAYWRIGHT_LOGIN_TIMEOUT_SECONDS": "60",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert provider_error.returncode != 0
    assert time.monotonic() - started < 5
    assert "AI_APICallError" in provider_error.stderr
    assert "safe diagnostics" in provider_error.stderr
    assert "test@example.invalid" not in provider_error.stderr
    assert "test-password" not in provider_error.stderr
    assert "test-totp-key" not in provider_error.stderr
    assert "123456" not in provider_error.stderr
    assert not (tmp_path / "gh-call").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    started = time.monotonic()
    global_deadline = subprocess.run(
        ["bash", str(helper)],
        env={
            **env,
            "FAKE_MODE": "global-deadline",
            "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "30",
            "PLAYWRIGHT_AGENT_TIMEOUT_SECONDS": "10",
            "PLAYWRIGHT_LOGIN_TIMEOUT_SECONDS": "2",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert global_deadline.returncode != 0
    assert time.monotonic() - started < 6
    assert "Playwright handoff timed out" in global_deadline.stderr
    assert not (tmp_path / "gh-call").exists()

    for path in tmp_path.iterdir():
        if path.is_file():
            path.unlink()
    silent_stall = subprocess.run(
        ["bash", str(helper)],
        env={**env, "FAKE_MODE": "silent-stall", "PLAYWRIGHT_HANDOFF_TIMEOUT_SECONDS": "10"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert silent_stall.returncode == 0
    assert "Primitive login made no progress; invoking Playwright recovery agent" in silent_stall.stderr
    assert "test-access" in (tmp_path / "auth.json").read_text()
    assert "secret set OPENCODE_AUTH_JSON" in (tmp_path / "gh-call").read_text()
    assert (tmp_path / "uv-calls").read_text().splitlines().count("step") >= 3


def test_primitives_fallback_executes_status_and_preserves_recoverable_step():
    helper = (Path(__file__).with_name("chatgpt-login-primitives-fallback.sh")).read_text(encoding="utf-8")
    status_start = helper.index('elif [[ "$command" == step ]]')
    status_end = helper.index('elif [[ "$command" =~', status_start)
    status_block = helper[status_start:status_end]
    assert 'uv run scripts/chatgpt-login.py step' in status_block
    assert 'step_status=$?' in status_block
    assert 'step_status == 1 || step_status == 2' in status_block
    assert 'continue' in status_block
    assert '|| true' not in status_block

    command_status_start = helper.index('elif [[ "$command" =~ ^(reload|go-back|go-forward|status)$ ]]')
    command_status_end = helper.index('else\n', command_status_start)
    command_status_block = helper[command_status_start:command_status_end]
    assert 'uv run scripts/chatgpt-login.py status' in command_status_block
    assert 'sanitize_status' in command_status_block
    assert '.[0:500]' in helper
    assert 'type == "object"' in helper
    assert '(.error == null)' in helper


def test_status_payload_marks_renamed_route_as_unknown_and_bounded():
    payload = chatgpt_login._status_payload(
        types.SimpleNamespace(
            url="https://auth.openai.com/sign-in-with-chatgpt-new?code=secret",
            title=lambda: "x" * 1000,
        ),
        blocking=None,
        code_ready=False,
        cdp_port=9222,
    )
    assert payload["step"] == "unknown"
    assert payload["blocking"].startswith("unknown authentication route")
    assert payload["url"] == "https://auth.openai.com/sign-in-with-chatgpt-new"
    assert len(payload["title"]) <= 500
