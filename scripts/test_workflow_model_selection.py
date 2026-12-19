from pathlib import Path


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
