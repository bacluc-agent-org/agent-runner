from pathlib import Path
import os
import subprocess
import tempfile


def test_workflows_can_choose_verified_openai_oauth_models():
    root = Path(__file__).parents[1]

    content = (root / ".github/workflows/refine-issues.yml").read_text()
    assert "OPENAI_REFRESH_TOKEN: ${{ secrets.CHATGPT_REFRESH_TOKEN }}" in content
    assert "mapfile -t openai_models < <(grep -E '^openai/'" in content
    assert '"${openai_models[@]}"' in content
    assert "openai/*)" in content
    assert '[[ -z "${OPENAI_PROXY_URL:-}" || -z "${OPENAI_PROXY_CALLER_KEY:-}" ]]' in content
    assert "No refinement model is available" in content
    assert 'configure_openai_model "$selection_model"' in content
    assert "standalone_args=(--standalone)" in content
    assert 'opencode run "${standalone_args[@]}" --agent' in content

    opencode = (root / ".github/workflows/opencode.yml").read_text()
    assert "OPENAI_REFRESH_TOKEN: ${{ secrets.CHATGPT_REFRESH_TOKEN }}" in opencode
    assert "mapfile -t openai_models < <(grep -E '^openai/'" in opencode
    assert '"${openai_models[@]}"' in opencode
    assert "openai/*)" in opencode
    assert "--agent model-discovery" in opencode
    assert 'configure_openai_model "$fallback_model"' in opencode
    assert 'configure_openai_model "$model"' in opencode
    assert 'opencode run "${discovery_standalone_args[@]}" --agent model-discovery' in opencode
    assert "discovery_standalone_args=(--standalone)" in opencode
    assert 'opencode run "${coordinator_standalone_args[@]}" --agent "$AGENT"' in opencode
    assert "coordinator_standalone_args=(--standalone)" in opencode
    assert "export OPENCODE_DB=" not in opencode
    assert "unset OPENAI_ACCESS_TOKEN OPENAI_REFRESH_TOKEN OPENCODE_AUTH_CONTENT" in opencode
    assert "baseURL:$baseURL,apiKey:$apiKey" in opencode
    oauth_selection = opencode[opencode.index('if [[ "$model" == openai/* ]] && [[ -n') :]
    assert oauth_selection.index('configure_openai_model "$model"') < oauth_selection.index(
        "exit 0"
    )
    assert oauth_selection.index("OPENCODE_CONFIG_CONTENT=%s") < oauth_selection.index(
        "exit 0"
    )


def test_setup_opencode_pins_cli_version_verified_with_chatgpt_oauth():
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    assert "npm install --global @opencode/cli@2.2.5" in setup
    assert "Materialize OpenCode auth" not in setup


def test_setup_opencode_skips_only_openai_proxy_when_refresh_fails():
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    refresh = setup[setup.index("- name: Refresh OpenAI OAuth") :]

    assert "refresh_output=\"$RUNNER_TEMP/chatgpt-oauth.json\"" in refresh
    assert "2> \"$refresh_error\"" in refresh
    assert "if OPENAI_REFRESH_TOKEN=\"${OPENAI_REFRESH_TOKEN:-}\" python3 scripts/refresh-token.py" in refresh
    assert "skipping OpenAI proxy startup" in refresh
    assert "exit 0" in refresh
    assert "OPENAI_PROXY_URL=\"$(head -n 1 \"$proxy_log\")/v1\"" in refresh
    assert "set +e" not in refresh


def _run_oauth_setup(mode, prefix=""):
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    step = setup[setup.index("- name: Refresh OpenAI OAuth") :]
    script = "\n".join(line[8:] for line in step.splitlines()[2:] if line.startswith("        "))
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        bin_dir = temp / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").write_text(
            "#!/bin/sh\n"
            "if [ \"$OAUTH_TEST_MODE\" = refresh-failure ]; then exit 7; fi\n"
            "if [ \"$OAUTH_TEST_MODE\" = malformed-json ]; then printf '{invalid' ; exit 0; fi\n"
            "printf '%s' '{\"access_token\":\"access\",\"refresh_token\":\"refresh\",\"expires_at\":123}'\n"
        )
        (bin_dir / "node").write_text(
            "#!/bin/sh\n"
            "if [ \"$OAUTH_TEST_MODE\" = valid ]; then printf '%s\\n' http://127.0.0.1:4312 > \"$OAUTH_PROXY_LOG\"; fi\n"
        )
        (bin_dir / "openssl").write_text("#!/bin/sh\nprintf caller-key\n")
        (bin_dir / "gh").write_text("#!/bin/sh\nexit 0\n")
        for executable in bin_dir.iterdir():
            executable.chmod(0o755)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{bin_dir}:{env['PATH']}",
                "OAUTH_TEST_MODE": mode,
                "OPENAI_REFRESH_TOKEN": "old-refresh",
                "RUNNER_TEMP": str(temp),
                "GITHUB_ENV": str(temp / "github-env"),
                "GITHUB_REPOSITORY": "bacluc-agent/agent-runner",
                "GITHUB_TOKEN": "token",
                "OAUTH_PROXY_LOG": str(temp / "openai-oauth-proxy.log"),
                "OAUTH_CALLS": str(temp / "calls"),
            }
        )
        result = subprocess.run(
            ["bash", "-c", prefix + script],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
        )
        calls = (temp / "calls").read_text() if (temp / "calls").exists() else ""
        github_env = (temp / "github-env").read_text() if (temp / "github-env").exists() else ""
        return result, calls, github_env


def test_setup_skips_proxy_after_refresh_failure():
    result, _, _ = _run_oauth_setup("refresh-failure")
    assert result.returncode == 0
    assert "skipping OpenAI proxy startup" in result.stderr


def test_setup_skips_proxy_after_malformed_refresh_json():
    result, _, _ = _run_oauth_setup("malformed-json")
    assert result.returncode == 0
    assert "returned invalid JSON" in result.stderr


def test_setup_terminates_and_waits_for_unready_proxy():
    setup = (Path(__file__).parents[1] / ".github/actions/setup-opencode/action.yml").read_text()
    step = setup[setup.index("- name: Refresh OpenAI OAuth") :]
    script = "\n".join(line[8:] for line in step.splitlines()[2:] if line.startswith("        "))
    prefix = (
        "kill() { printf '%s %s\\n' kill \"$*\" >> \"$OAUTH_CALLS\"; "
        "case \"$1\" in -0) return 1;; *) return 0;; esac; }\n"
        "wait() { printf '%s %s\\n' wait \"$*\" >> \"$OAUTH_CALLS\"; return 0; }\n"
    )
    result, calls, _ = _run_oauth_setup("unready", prefix)
    assert result.returncode == 0
    assert "kill " in calls
    assert "wait " in calls


def test_setup_keeps_ready_proxy_configuration():
    result, _, github_env = _run_oauth_setup("valid")
    assert result.returncode == 0
    assert "OPENAI_PROXY_URL=http://127.0.0.1:4312/v1" in github_env
    assert "OPENAI_PROXY_CALLER_KEY=caller-key" in github_env
