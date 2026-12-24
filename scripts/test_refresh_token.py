import importlib.util
import json
from pathlib import Path
import urllib.parse


spec = importlib.util.spec_from_file_location(
    "refresh_token", Path(__file__).with_name("refresh-token.py")
)
assert spec and spec.loader
refresh_token = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh_token)


def test_current_refresh_token_reads_standalone_secret(monkeypatch):
    monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "standalone-refresh")
    assert refresh_token.current_refresh_token() == "standalone-refresh"


def test_current_refresh_token_returns_none_without_standalone_secret(monkeypatch):
    monkeypatch.delenv("OPENAI_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCODE_AUTH_CONTENT", raising=False)
    assert refresh_token.current_refresh_token() is None


def test_refresh_tokens_constructs_request_and_returns_tokens(monkeypatch):
    monkeypatch.setenv("OPENAI_OAUTH_CLIENT_ID", "effective-client-id")
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {"access_token": "fresh-access", "refresh_token": "fresh-refresh"}
            ).encode()

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(refresh_token.urllib.request, "urlopen", fake_urlopen)

    assert refresh_token.refresh_tokens("previous-refresh") == {
        "access_token": "fresh-access",
        "refresh_token": "fresh-refresh",
    }

    request = captured["request"]
    assert urllib.parse.parse_qs(request.data.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["previous-refresh"],
        "client_id": ["effective-client-id"],
        "scope": ["openid profile email offline_access"],
    }
    assert captured["timeout"] == 30


def test_refresh_outputs_tokens_without_writing_opencode_auth(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "previous-refresh")
    monkeypatch.setattr(refresh_token.time, "time", lambda: 0)
    monkeypatch.setattr(
        refresh_token,
        "refresh_tokens",
        lambda value: {
            "access_token": "fresh-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 3600,
        },
    )
    monkeypatch.setattr(
        refresh_token,
        "write_auth_file",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must stay outside OpenCode")),
        raising=False,
    )

    assert refresh_token.main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "access_token": "fresh-access",
        "refresh_token": "rotated-refresh",
        "expires_at": 3600000,
    }


def test_refresh_failure_returns_nonzero_without_json(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "stale-refresh")
    monkeypatch.setattr(
        refresh_token,
        "refresh_tokens",
        lambda value: (_ for _ in ()).throw(RuntimeError("refresh rejected")),
    )

    assert refresh_token.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Token refresh failed after retries" in captured.err


def test_missing_access_token_returns_nonzero_without_json(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_REFRESH_TOKEN", "stale-refresh")
    monkeypatch.setattr(refresh_token, "refresh_tokens", lambda value: {})

    assert refresh_token.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no access token" in captured.err
