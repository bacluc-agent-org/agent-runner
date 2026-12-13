import os
import shutil
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from selection_tiers import Candidate, parse_branches, render_prompt

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/hourly-issue.yml"


def candidate(number=1, **values):
    defaults = dict(
        number=number,
        title="Issue",
        labels=[],
        created_at="2026-01-01T00:00:00Z",
        attempts=0,
        recent_attempts=0,
    )
    defaults.update(values)
    return Candidate(**defaults)


def test_branch_history_and_recent_repeat():
    branches = ["agent-run/330-37135909176", "issue-2-37135909177", "invalid"]
    assert parse_branches(branches) == [(2, 37135909177), (330, 37135909176)]
    assert not any(__import__("re").search(r"issue-[0-9]+", branch) for branch in branches[:1])
    assert candidate(330, attempts=1).attempts == 1
    assert candidate(9, attempts=3, recent_attempts=1).recent_attempts == 1


def test_durable_attempt_label_counts_as_history_without_branch():
    import json
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from subprocess import run

    with TemporaryDirectory() as directory:
        candidates = Path(directory) / "candidates.json"
        branches = Path(directory) / "branches.txt"
        tail = Path(directory) / "tail.txt"
        candidates.write_text(json.dumps([{"number": 42, "labels": [{"name": "agent-attempted"}]}]))
        branches.write_text("")
        tail.write_text("Choose\n")
        result = run(["python3", "scripts/selection_tiers.py", "--candidates", str(candidates), "--branches", str(branches), "--tail-file", str(tail)], check=True, capture_output=True, text=True)
    assert "attempts for 42: 1" in result.stderr
    assert "[attempts: 1] [recent-attempts: 0]" in result.stdout


def test_render_prompt_randomizes_all_candidates(monkeypatch):
    better, awaiting = candidate(2), candidate(3)
    big = candidate(4)
    big.body = "x" * 3000
    big.labels = ["many", "labels"]
    import random

    monkeypatch.setattr(random, "shuffle", lambda items: items.reverse())
    prompt = render_prompt([better, awaiting], "Reply\nSELECTED_ISSUE: <number>")
    assert prompt.index("3: Issue") < prompt.index("2: Issue")
    assert "[attempts: 0] [recent-attempts: 0]" in prompt
    assert "avoid" not in prompt.lower()
    assert prompt.rstrip().endswith("SELECTED_ISSUE: <number>")


def test_workflow_fetches_all_search_pages_and_passes_all_tiers():
    if not WORKFLOW.exists():
        return
    workflow = WORKFLOW.read_text()
    assert 'gh api --paginate --slurp "search/issues?' in workflow
    assert '> "$search_json.pages"' in workflow
    assert 'jq \'[.[] | .items[]]\' "$search_json.pages" > "$search_json"' in workflow
    assert "--jq" not in next(
        line for line in workflow.splitlines() if "search/issues?" in line
    )
    assert "&per_page=100\"" in workflow
    assert "sort:created-asc" not in workflow
    tail = (Path(__file__).parents[1] / "scripts/issue-selection-tail.txt").read_text()
    assert "includes all eligible issues" in tail
    assert "do not favor new issues solely because they are unattempted" in tail


def test_hourly_workflow_logs_lookup_and_selector_durations():
    if not WORKFLOW.exists():
        return
    content = WORKFLOW.read_text()
    for label in (
        "GitHub lookup duration: candidate search and collection",
        "GitHub lookup duration: repository branches",
        "Issue selector duration:",
    ):
        assert label in content


def test_hourly_selection_uses_candidate_metadata_without_preselection_research():
    if not WORKFLOW.exists():
        return
    content = WORKFLOW.read_text()
    assert "gh pr list -R" not in content
    assert 'gh issue view "$num"' not in content
    assert 'gh pr view "$pr_number"' not in content
    assert 'gh api --paginate --slurp "repos/$pr_repo/pulls/$pr_number/commits"' not in content
    assert 'gh issue edit "$issue_number" -R "$ISSUE_REPOSITORY" --add-label agent-running,agent-attempted' in content
    selector = (Path(__file__).parent / "selection_tiers.py").read_text()
    assert "issue_runs = [run for candidate, run in runs if candidate == number]" in selector
    assert "[PR:" not in selector
    assert "[last-human-feedback:" not in selector


def test_selector_retries_invocation_failures_on_distinct_eligible_models_only():
    if not WORKFLOW.exists():
        return
    content = WORKFLOW.read_text()
    retry = content[content.index('selection="$RUNNER_TEMP/selection.out"'):content.index("if ! grep -q '[^[:space:]]' \"$selection\"")]
    assert "while (( selection_status != 0 && selection_retry_count < 2 ))" in retry
    assert "((selection_retry_count+=1))" in retry
    assert "((selection_retry_count++))" not in retry
    assert "retry_candidates=(" in retry
    assert '[[ "$candidate" == "$selection_model" ]] && continue' in retry
    assert 'grep -Fxq "$candidate" "$available_models_file"' in retry
    assert '[[ -n "$OPENROUTER_API_KEY" ]] || continue' in retry
    assert "grep -Ev -f scripts/model-deny-list.txt" in retry
    assert '[[ -n "$OPENCODE_GO_API_KEY" ]] || continue' in retry
    assert '[[ -n "$OPENCODE_GO_2_API_KEY" ]] || continue' in retry
    assert "selection_status != 0" in retry
    assert 'if (( selection_status == 0 )) && [[ -f "$RUNNER_TEMP/opencode-fatal.json" ]]; then' in retry
    assert "! grep -Eq '^SELECTED_ISSUE:" in retry
    assert 'sleep 0.1' in retry
    assert "selection_status=1" in retry
    assert content.index("if ! grep -q '[^[:space:]]' \"$selection\"") > content.index("if (( selection_status != 0 )); then")


def test_issue_selection_and_refinement_can_choose_verified_openai_oauth_models():
    root = Path(__file__).parents[1]
    for workflow_name, empty_message in (
        ("refine-issues.yml", "No refinement model is available"),
    ):
        content = (root / ".github/workflows" / workflow_name).read_text()
        assert "OPENAI_REFRESH_TOKEN: ${{ secrets.CHATGPT_REFRESH_TOKEN }}" in content
        assert "mapfile -t openai_models < <(grep -E '^openai/'" in content
        assert '"${openai_models[@]}"' in content
        assert "openai/*)" in content
        assert '[[ -z "${AISIX_PROXY_URL:-}" || -z "${AISIX_CALLER_KEY:-}" ]]' in content
        assert empty_message in content
        assert 'configure_openai_model "$selection_model"' in content
        assert 'standalone_args=(--standalone)' in content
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
    assert 'discovery_standalone_args=(--standalone)' in opencode
    assert 'opencode run "${coordinator_standalone_args[@]}" --agent coordinator' in opencode
    assert 'coordinator_standalone_args=(--standalone)' in opencode
    assert "export OPENCODE_DB=" not in opencode
    assert 'unset OPENAI_ACCESS_TOKEN OPENAI_REFRESH_TOKEN OPENCODE_AUTH_CONTENT' in opencode
    assert 'baseURL:$baseURL,apiKey:$apiKey' in opencode
    oauth_selection = opencode[opencode.index('if [[ "$model" == openai/* ]] && [[ -n') :]
    assert oauth_selection.index('configure_openai_model "$model"') < oauth_selection.index('exit 0')
    assert oauth_selection.index('OPENCODE_CONFIG_CONTENT=%s') < oauth_selection.index('exit 0')


def test_setup_opencode_pins_cli_version_verified_with_chatgpt_oauth():
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    assert "npm install --global @opencode/cli@2.2.5" in setup


def test_setup_opencode_refreshes_tokens_outside_opencode_and_starts_aisix():
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    assert "python3 scripts/refresh-token.py" in setup
    assert "# renovate: datasource=docker depName=ghcr.io/api7/aisix\n        AISIX_VERSION=1.8.0" in setup
    assert 'AISIX_IMAGE="ghcr.io/api7/aisix:$AISIX_VERSION"' in setup
    assert "CHATGPT_ACCESS_TOKEN" in setup
    assert "CHATGPT_REFRESH_TOKEN" in setup
    assert "Materialize OpenCode auth" not in setup


def test_setup_opencode_degrades_when_oauth_refresh_fails():
    root = Path(__file__).parents[1]
    setup = (root / ".github/actions/setup-opencode/action.yml").read_text()
    assert "::warning::ChatGPT OAuth refresh failed; continuing without AISIX/OpenAI models" in setup
    assert 'rm -f "$RUNNER_TEMP/chatgpt-oauth.json"' in setup
    assert "printf 'OPENAI_ACCESS_TOKEN=\\n'" in setup
    assert "printf 'OPENAI_REFRESH_TOKEN=\\n'" in setup
    assert "printf 'OPENCODE_AUTH_CONTENT=\\n'" in setup
    failure = setup[setup.index("if ! OPENAI_REFRESH_TOKEN=") : setup.index("AISIX_CALLER_KEY=")]
    assert "exit 0" in failure
    assert "CHATGPT_ACCESS_TOKEN" not in failure


def test_opencode_selection_skips_openai_without_aisix():
    root = Path(__file__).parents[1]
    opencode = (root / ".github/workflows/opencode.yml").read_text()
    assert '[[ -n "${AISIX_PROXY_URL:-}" ]] || deny_re="${deny_re}|^openai/"' in opencode
    refine = (root / ".github/workflows/refine-issues.yml").read_text()
    assert '[[ -n "${AISIX_PROXY_URL:-}" ]] || fallback_deny_re="${fallback_deny_re}|^openai/"' in refine
    fallback = refine[refine.index('fallback_deny_re=') : refine.index("selection_source='last resort")]
    assert 'grep -Ev "$fallback_deny_re" "$available_models_file"' in fallback


def test_opencode_prefers_paid_models_before_free_big_pickle():
    root = Path(__file__).parents[1]
    opencode = (root / ".github/workflows/opencode.yml").read_text()
    preferred = opencode[
        opencode.index("for candidate in ") : opencode.index("; do", opencode.index("for candidate in "))
    ]
    assert (
        preferred.index("'opencode-go-openai/qwen3.8-flash'")
        < preferred.index('"${openai_models[@]}"')
        < preferred.index("'opencode/big-pickle'")
    )
    openai_case = opencode[opencode.index("openai/*)") : opencode.index(";;", opencode.index("openai/*)"))]
    assert '[[ -z "${AISIX_PROXY_URL:-}" || -z "${AISIX_CALLER_KEY:-}" ]]' in openai_case
    assert "auth.json" not in openai_case


def test_opencode_discovery_receives_only_allowed_models():
    root = Path(__file__).parents[1]
    opencode = (root / ".github/workflows/opencode.yml").read_text()
    discovery = opencode[opencode.index('discovery_available_models=') : opencode.index('stop_token="$(openssl rand -hex 32)"', opencode.index('discovery_available_models='))]
    assert 'discovery_available_models="$(grep -Ev "$deny_re" "$available_models_file" || true)"' in discovery
    assert '"$discovery_available_models"' in discovery
    assert '"$AVAILABLE_MODELS"' not in discovery


def test_opencode_denies_explicit_bare_alias_after_resolution():
    root = Path(__file__).parents[1]
    opencode = (root / ".github/workflows/opencode.yml").read_text()
    resolved_selection = opencode[
        opencode.index('if [[ "$resolution" == available ]]') : opencode.index(
            "printf '\\n\\n\\n\\n\\n\\n'", opencode.index('if [[ "$resolution" == available ]]')
        )
    ]

    assert 'grep -Eq "$deny_re" <<<"$resolved"' in resolved_selection
    assert '[[ -z "$requested" ]] && grep -Eq "$deny_re" <<<"$resolved"' not in resolved_selection
    deny_list = (root / "scripts/model-deny-list.txt").read_text()
    assert "/deepseek-v4\\.1-flash-free" in deny_list
    assert "/flint-40b-free" in deny_list


def test_opencode_keeps_allowed_bare_alias_resolution():
    root = Path(__file__).parents[1]
    opencode = (root / ".github/workflows/opencode.yml").read_text()

    assert '"qwen-3.8-flash": "opencode-go-openai/qwen3.8-flash"' in opencode
    assert 'if [[ "$resolution" == available ]]' in opencode
    assert 'model="$resolved"' in opencode


def test_opencode_executes_alias_resolution_and_deny_fallback():
    root = Path(__file__).parents[1]
    workflow = (root / ".github/workflows/opencode.yml").read_text()
    step_start = workflow.index("      - name: Select model")
    run_start = workflow.index("        run: |\n", step_start) + len("        run: |\n")
    step_end = workflow.index("\n      - name:", run_start)
    script = "\n".join(line[10:] for line in workflow[run_start:step_end].splitlines())

    with TemporaryDirectory() as directory:
        temp = Path(directory)
        shutil.copytree(root / "scripts", temp / "agent-runner" / "scripts")
        script_path = temp / "select-model.sh"
        script_path.write_text(script)

        def select(requested, available):
            environment = os.environ.copy()
            environment.update(
                {
                    "MODEL_TEXT": requested,
                    "MODEL_CHOICE": "auto",
                    "AVAILABLE_MODELS": "\n".join(available),
                    "GITHUB_TOKEN": "token",
                    "BACLUC_AGENT_GITHUB_TOKEN": "token",
                    "OPENCODE_GO_API_KEY": "go-key",
                    "OPENCODE_GO_2_API_KEY": "",
                    "OPENCODE_AUTH_CONTENT": "",
                    "OPENROUTER_API_KEY": "",
                    "PROMPT": "test prompt",
                    "RUNNER_TEMP": str(temp),
                    "GITHUB_OUTPUT": str(temp / "output"),
                    "DISCOVERY_TIMEOUT": "1",
                }
            )
            return run(["bash", str(script_path)], capture_output=True, text=True, env=environment)

        denied = select(
            "deepseek-v4.1-flash-free",
            [
                "opencode/deepseek-v4.1-flash-free",
                "opencode-go-openai/qwen3.8-flash",
            ],
        )
        assert denied.returncode == 0, denied.stderr
        assert "resolved to deny-listed model" in denied.stdout
        assert "Chosen model is opencode-go-openai/qwen3.8-flash" in denied.stdout

        allowed = select(
            "qwen-3.8-flash",
            ["opencode-go-openai/qwen3.8-flash"],
        )
        assert allowed.returncode == 0, allowed.stderr
        assert "Model availability: requested qwen-3.8-flash is available" in allowed.stdout
        assert "Chosen model is opencode-go-openai/qwen3.8-flash" in allowed.stdout


def test_selection_tail_requires_fast_tool_free_selection():
    tail = (Path(__file__).parents[1] / "scripts/issue-selection-tail.txt").read_text()
    agent = (Path(__file__).parents[1] / ".opencode/agent/issue-selector.md").read_text()
    assert "End with the exact final line: SELECTED_ISSUE: <number>" in tail
    assert "No text may follow that line." in tail
    assert "Do not use tools or perform research." in tail
    assert '  "*": deny' in agent
    assert "do not run commands, browse, fetch URLs, or look up issues or pull requests during selection" in agent
    assert "choose the best-so-far candidate" in tail
    assert 'note the doubt inside the implementation prompt' in tail
