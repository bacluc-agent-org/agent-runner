import base64
import concurrent.futures
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def start_proxy(upstream, oauth, access, refresh, caller="caller", extra_env=None):
    env = {
        **os.environ,
        "OPENAI_ACCESS_TOKEN": access,
        "OPENAI_REFRESH_TOKEN": refresh,
        "OPENAI_OAUTH_UPSTREAM": upstream,
        "OPENAI_OAUTH_TOKEN_URL": oauth,
        "OPENAI_OAUTH_REFRESH_SKEW_MS": "600000",
        "OPENAI_OAUTH_CALLER_KEY": caller,
    }
    env.update(extra_env or {})
    return subprocess.Popen(
        ["node", "--experimental-strip-types", str(PROXY)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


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


def test_proxy_uses_canonical_client_id_and_current_opencode_version():
    state = {"refresh_body": None, "path": None, "headers": None}

    class OAuth(BaseHTTPRequestHandler):
        def do_POST(self):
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
            assert state["path"] == "/backend-api/codex/models?client_version=2.2.5"
            assert state["headers"]["User-Agent"] == "opencode/2.2.5"
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_proxy_persists_rotated_refresh_token(tmp_path):
    fresh = token("account-42")
    rotated = "rotated-refresh-token"
    persisted = tmp_path / "persisted-token"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f"cat > {persisted}\n"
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
            assert persisted.read_text() == rotated
        finally:
            if process.poll() is None:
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
