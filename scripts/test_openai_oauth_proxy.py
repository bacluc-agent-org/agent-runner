import base64
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest


ROOT = Path(__file__).parents[1]
PROXY = ROOT / "scripts" / "openai-oauth-proxy.ts"


def token(account_id="account", expires_at=None):
    payload = {"https://api.openai.com/auth": {"chatgpt_account_id": account_id}}
    if expires_at is not None:
        payload["exp"] = expires_at
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


class Server:
    def __init__(self, handler):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.thread.join()


def start_proxy(upstream, oauth, access, refresh, caller="caller", extra_env=None, merged_output=False):
    env = {
        **os.environ,
        "OPENAI_ACCESS_TOKEN": access,
        "OPENAI_REFRESH_TOKEN": refresh,
        "OPENAI_OAUTH_UPSTREAM": upstream,
        "OPENAI_OAUTH_TOKEN_URL": oauth,
        "OPENAI_OAUTH_REFRESH_SKEW_MS": "600000",
        "OPENAI_OAUTH_CALLER_KEY": caller,
    }
    # Live runner jobs export the real proxy's settings via GITHUB_ENV; without
    # this the proxy's fallback chain ignores the test values below.
    for name in (
        "OPENAI_PROXY_CALLER_KEY",
        "OPENAI_ACCESS_TOKEN_EXPIRES_AT",
        "OPENAI_OAUTH_CLIENT_ID",
        "OPENCODE_VERSION",
    ):
        env.pop(name, None)
    env.update(extra_env or {})
    popen_kwargs = {"cwd": ROOT, "env": env, "text": True}
    if merged_output:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log") as placeholder:
            log_path = Path(placeholder.name)
        log_handle = log_path.open("w")
        popen_kwargs.update(stdout=log_handle, stderr=log_handle)
    else:
        popen_kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process = subprocess.Popen(
        ["node", "--experimental-strip-types", str(PROXY)],
        **popen_kwargs,
    )
    if merged_output:
        log_handle.close()
        process.merged_log = log_path
    return process


@pytest.mark.skipif(sys.version_info < (3, 9), reason="requires modern Python")
def test_proxy_refreshes_once_rewrites_codex_and_streams():
    state = {"refreshes": 0, "headers": None, "body": None}
    fresh = token("account-42")

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            state["refreshes"] += 1
            import time

            time.sleep(0.1)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"access_token": fresh, "expires_in": 3600}).encode())

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            state["headers"] = dict(self.headers)
            state["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: hello\n\n")

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[]}')

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(upstream.url, oauth.url + "/oauth/token", token(expires_at=1), "old-refresh")
        try:
            line = process.stdout.readline().strip()
            assert line.startswith("http://127.0.0.1:")
            import urllib.request

            def request_once():
                request = urllib.request.Request(
                    line + "/v1/responses",
                    data=b'{"model":"gpt-6-luna","stream":true}',
                    headers={"Authorization": "Bearer caller", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(request) as response:
                    return response.read()

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                assert list(executor.map(lambda _: request_once(), range(2))) == [b"data: hello\n\n"] * 2
            assert state["refreshes"] == 1
            assert state["headers"]["Authorization"] == f"Bearer {fresh}"
            assert state["headers"]["ChatGPT-Account-Id"] == "account-42"
            assert state["headers"]["Originator"] == "opencode"
            assert state["body"] == b'{"model":"gpt-6-luna","stream":true}'
        finally:
            process.terminate()
            process.wait(timeout=5)


@pytest.mark.parametrize(
    ("configured_client_id", "expected_client_id", "configured_version", "expected_version"),
    [
        (None, "app_EMoamEEZ73f0CkXaXp7hrann", "", "2.4.5"),
        ("custom-client-id", "custom-client-id", "2.5.0", "2.5.0"),
    ],
)
def test_proxy_uses_default_or_configured_client_id(
    configured_client_id, expected_client_id, configured_version, expected_version
):
    state = {"refresh_body": None, "refresh_headers": None, "path": None, "headers": None}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            state["refresh_headers"] = dict(self.headers)
            state["refresh_body"] = self.rfile.read(
                int(self.headers["Content-Length"])
            ).decode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"access_token": token("account"), "expires_in": 3600}).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["path"] = self.path
            state["headers"] = dict(self.headers)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[]}')

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token(expires_at=1),
            "refresh",
            extra_env={
                "OPENAI_OAUTH_CLIENT_ID": configured_client_id or "",
                "OPENCODE_VERSION": configured_version,
            },
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.request
            from urllib.parse import parse_qs

            request = urllib.request.Request(
                line + "/v1/models",
                headers={"Authorization": "Bearer caller"},
            )
            with urllib.request.urlopen(request) as response:
                response.read()
            assert parse_qs(state["refresh_body"])["client_id"] == [
                expected_client_id
            ]
            assert state["refresh_headers"]["User-Agent"] == f"opencode/{expected_version}"
            assert state["path"] == f"/backend-api/codex/models?client_version={expected_version}"
            assert state["headers"]["User-Agent"] == f"opencode/{expected_version}"
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_treats_empty_env_overrides_as_unset():
    state = {"refresh_body": None, "refresh_headers": None, "path": None, "headers": None}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            state["refresh_headers"] = dict(self.headers)
            state["refresh_body"] = self.rfile.read(
                int(self.headers["Content-Length"])
            ).decode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"access_token": token("account"), "expires_in": 3600}).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["path"] = self.path
            state["headers"] = dict(self.headers)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[]}')

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token(expires_at=1),
            "refresh",
            extra_env={"OPENAI_OAUTH_CLIENT_ID": "", "OPENCODE_VERSION": ""},
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.request
            from urllib.parse import parse_qs

            request = urllib.request.Request(
                line + "/v1/models",
                headers={"Authorization": "Bearer caller"},
            )
            with urllib.request.urlopen(request) as response:
                response.read()
            assert parse_qs(state["refresh_body"])["client_id"] == [
                "app_EMoamEEZ73f0CkXaXp7hrann"
            ]
            assert state["refresh_headers"]["User-Agent"] == "opencode/2.4.5"
            assert state["path"] == "/backend-api/codex/models?client_version=2.4.5"
            assert state["headers"]["User-Agent"] == "opencode/2.4.5"
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_persists_rotated_refresh_token(tmp_path):
    fresh = token("account-42")
    rotated = "rotated-refresh-token"
    persisted_access = tmp_path / "persisted-access"
    persisted_refresh = tmp_path / "persisted-refresh"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$3" in\n'
        f"  CHATGPT_ACCESS_TOKEN) cat > {persisted_access} ;;\n"
        f"  CHATGPT_REFRESH_TOKEN) cat > {persisted_refresh} ;;\n"
        "esac\n"
    )
    gh.chmod(0o755)

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "access_token": fresh,
                        "refresh_token": rotated,
                        "expires_in": 3600,
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token(expires_at=1),
            "old-refresh",
            extra_env={
                "OPENAI_REFRESH_TOKEN_PERSIST": "1",
                "GITHUB_REPOSITORY": "owner/repo",
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
            },
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.request

            request = urllib.request.Request(
                line + "/v1/models",
                headers={"Authorization": "Bearer caller"},
            )
            with urllib.request.urlopen(request) as response:
                response.read()
            process.terminate()
            process.wait(timeout=5)
            assert persisted_access.read_text() == fresh
            assert persisted_refresh.read_text() == rotated
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_proxy_persists_rotated_refresh_token_before_request_completes(tmp_path):
    fresh = token("account-42")
    rotated = "rotated-refresh-token"
    persisted_access = tmp_path / "persisted-access"
    persisted_refresh = tmp_path / "persisted-refresh"
    args_log = tmp_path / "gh-args.txt"
    env_log = tmp_path / "gh-env.txt"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" >> {args_log}\n"
        f"printf '%s' \"$GH_TOKEN\" > {env_log}\n"
        "sleep 0.2\n"
        'case "$3" in\n'
        f"  CHATGPT_ACCESS_TOKEN) cat > {persisted_access} ;;\n"
        f"  CHATGPT_REFRESH_TOKEN) cat > {persisted_refresh} ;;\n"
        "esac\n"
    )
    gh.chmod(0o755)
    state = {"persisted_at_request": None}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "access_token": fresh,
                        "refresh_token": rotated,
                        "expires_in": 3600,
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["persisted_at_request"] = persisted_refresh.exists()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token(expires_at=1),
            "old-refresh",
            extra_env={
                "OPENAI_REFRESH_TOKEN_PERSIST": "1",
                "GITHUB_REPOSITORY": "owner/repo",
                "BACLUC_AGENT_GITHUB_TOKEN": "secret-gh-token",
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
            },
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.request

            request = urllib.request.Request(
                line + "/v1/models",
                headers={"Authorization": "Bearer caller"},
            )
            with urllib.request.urlopen(request) as response:
                assert response.read() == b"ok"
            assert state["persisted_at_request"] is True
            args = args_log.read_text()
            assert "secret" in args
            assert "set" in args
            assert "CHATGPT_REFRESH_TOKEN" in args
            assert "--repo" in args
            assert "owner/repo" in args
            assert env_log.read_text() == "secret-gh-token"
        finally:
            process.terminate()
            process.wait(timeout=5)
            assert persisted_access.read_text() == fresh
            assert persisted_refresh.read_text() == rotated


def test_proxy_rejects_missing_or_wrong_caller_key():
    state = {"upstream_calls": 0}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(500)
            self.end_headers()

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["upstream_calls"] += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token("account"),
            "refresh",
            caller="expected",
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.error
            import urllib.request

            for headers in [{}, {"Authorization": "Bearer wrong"}]:
                request = urllib.request.Request(line + "/v1/models", headers=headers)
                with pytest.raises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(request)
                assert err.value.code == 401
            assert state["upstream_calls"] == 0
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_forwards_chunked_large_request():
    payload = b"chunk-" * 200000
    state = {"body": b""}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"access_token": token("account")}).encode())

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            chunks = []
            while True:
                size = int(self.rfile.readline().strip(), 16)
                if not size:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            state["body"] = b"".join(chunks)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(upstream.url, oauth.url + "/oauth/token", token("account"), "refresh")
        try:
            line = process.stdout.readline().strip()
            import http.client
            from urllib.parse import urlsplit

            address = urlsplit(line)
            connection = http.client.HTTPConnection(address.hostname, address.port)
            connection.putrequest("POST", "/v1/responses")
            connection.putheader("Authorization", "Bearer caller")
            connection.putheader("Transfer-Encoding", "chunked")
            connection.endheaders()
            for offset in range(0, len(payload), 8192):
                chunk = payload[offset : offset + 8192]
                connection.send(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            connection.send(b"0\r\n\r\n")
            assert connection.getresponse().status == 200
            assert state["body"] == payload
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_fails_closed_when_refresh_token_persistence_fails(tmp_path):
    refresh_tokens = []
    state = {"upstream_calls": 0}
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\nexec 0<&-\nexit 1\n")
    gh.chmod(0o755)

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            refresh_tokens.append(parse_qs(body)["refresh_token"][0])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "access_token": token("account"),
                        "refresh_token": "rotated-refresh-token",
                        "expires_in": 3600,
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["upstream_calls"] += 1
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            token(expires_at=1),
            "old-refresh",
            extra_env={
                "OPENAI_REFRESH_TOKEN_PERSIST": "1",
                "GITHUB_REPOSITORY": "owner/repo",
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
            },
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.error
            import urllib.request

            for _ in range(2):
                request = urllib.request.Request(
                    line + "/v1/models",
                    headers={"Authorization": "Bearer caller"},
                )
                with pytest.raises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(request)
                assert err.value.code == 502
            assert refresh_tokens == ["old-refresh", "old-refresh"]
            assert state["upstream_calls"] == 0
        finally:
            process.terminate()
            process.wait(timeout=5)


def one_request(access, refresh, skew_env):
    state = {"oauth_calls": 0, "upstream_auth": None}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            state["oauth_calls"] += 1
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "access_token": token("account"),
                        "refresh_token": "rotated-refresh-token",
                        "expires_in": 3600,
                    }
                ).encode()
            )

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["upstream_auth"] = self.headers["Authorization"]
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            access,
            refresh,
            extra_env={"OPENAI_OAUTH_REFRESH_SKEW_MS": skew_env},
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.request

            request = urllib.request.Request(
                line + "/v1/models",
                headers={"Authorization": "Bearer caller"},
            )
            with urllib.request.urlopen(request) as response:
                response.read()
            return state
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_uses_exact_skew_override():
    access = token("account", expires_at=int(time.time()) + 120)
    state = one_request(access, "refresh", "60000")
    assert state["oauth_calls"] == 0
    assert state["upstream_auth"] == f"Bearer {access}"


def test_proxy_random_skew_refreshes_within_min_bound():
    state = one_request(token("account", expires_at=int(time.time()) + 250), "refresh", "")
    assert state["oauth_calls"] == 1
    assert state["upstream_auth"] == f"Bearer {token('account')}"


def test_proxy_random_skew_waits_beyond_max_bound():
    access = token("account", expires_at=int(time.time()) + 650)
    state = one_request(access, "refresh", "")
    assert state["oauth_calls"] == 0
    assert state["upstream_auth"] == f"Bearer {access}"


def test_proxy_refreshes_when_access_token_empty():
    state = one_request("", "refresh", "600000")
    assert state["oauth_calls"] == 1
    assert state["upstream_auth"] == f"Bearer {token('account')}"


def test_proxy_merged_log_keeps_url_extractable():
    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"access_token": token("account"), "expires_in": 3600}).encode()
            )

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth:
        process = start_proxy(
            "http://127.0.0.1:9",
            oauth.url + "/oauth/token",
            "",
            "refresh",
            extra_env={"OPENAI_OAUTH_REFRESH_SKEW_MS": "600000"},
            merged_output=True,
        )
        try:
            deadline = time.time() + 10
            output = ""
            log_path = process.merged_log
            while time.time() < deadline:
                output = log_path.read_text()
                if re.search(r"^http://127\.0\.0\.1:[0-9]+$", output, re.MULTILINE):
                    break
                time.sleep(0.1)
            lines = [line for line in output.splitlines() if line]
            assert lines[0].startswith("openai oauth proxy refresh skew: ")
            url_lines = [line for line in lines if re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", line)]
            assert len(url_lines) == 1
        finally:
            process.terminate()
            process.wait(timeout=5)


@pytest.mark.parametrize(
    ("access", "oauth_status"),
    [("", 401), (token("account", expires_at=1), 500)],
)
def test_proxy_returns_502_when_on_demand_refresh_fails(access, oauth_status):
    state = {"oauth_calls": 0, "upstream_calls": 0}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
            state["oauth_calls"] += 1
            self.send_response(oauth_status)
            self.end_headers()

        def log_message(self, *_):
            pass

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            state["upstream_calls"] += 1
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with Server(OAuth) as oauth, Server(Upstream) as upstream:
        process = start_proxy(
            upstream.url,
            oauth.url + "/oauth/token",
            access,
            "refresh",
            extra_env={"OPENAI_OAUTH_REFRESH_SKEW_MS": "600000"},
        )
        try:
            line = process.stdout.readline().strip()
            import urllib.error
            import urllib.request

            for _ in range(2):
                request = urllib.request.Request(
                    line + "/v1/models",
                    headers={"Authorization": "Bearer caller"},
                )
                with pytest.raises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(request)
                assert err.value.code == 502
                assert process.poll() is None
            assert state["oauth_calls"] == 2
            assert state["upstream_calls"] == 0
        finally:
            process.terminate()
            process.wait(timeout=5)
