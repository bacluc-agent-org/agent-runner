import json
import os
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path


ROOT = Path(__file__).parents[1]
OPENCODE_WORKFLOW = ROOT / ".github/workflows/opencode.yml"


def test_run_result_replies_only_to_newer_human_feedback():
    workflow = OPENCODE_WORKFLOW.read_text()
    start = workflow.index('if [[ -n "${COMMENT_ID:-}" ]]', workflow.index('--mode finish'))
    end = workflow.index('\n          fi', workflow.index('gh issue comment', start))
    fragment = workflow[start:end + len('\n          fi')]
    setup = """
    COMMENT_ID=1 ISSUE_NUMBER=2 ISSUE_REPOSITORY=owner/repo actor=bot
    progress_baseline=2026-09-26T20:00:00Z
    gh() {
      case "$2:${!#}" in
        view:*.body*) echo 'Please retry' ;;
        view:*createdAt*) echo "$feedback" ;;
        comment:*) echo "${!#}" ;;
        *) return 1 ;;
      esac
    }
    """
    for feedback in ('none', '', '2026-09-26T20:00:00Z', '2026-09-26T20:00:01Z'):
        result = subprocess.run(
            ['bash', '-euo', 'pipefail', '-c', setup + fragment],
            env={'feedback': feedback}, capture_output=True, text=True, check=True,
        )
        if feedback == '2026-09-26T20:00:01Z':
            assert result.stdout.endswith('> Please retry\n')
        else:
            assert result.stdout == '', feedback


def _run_fragment(fragment, command_status, tee_status, command_output=""):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        github_output = root / "github-output"
        bin_dir = root / "bin"
        bin_dir.mkdir()
        timeout = bin_dir / "timeout"
        timeout.write_text(
            "#!/usr/bin/env bash\nprintf '%s\\n' \"${FAKE_COMMAND_OUTPUT:-}\"\nexit \"$FAKE_COMMAND_STATUS\"\n"
        )
        timeout.chmod(0o755)
        tee = bin_dir / "tee"
        tee.write_text(
            "#!/usr/bin/env bash\ncat > \"${!#}\"\nexit \"$FAKE_TEE_STATUS\"\n"
        )
        tee.chmod(0o755)
        environment = dict(
            os.environ,
            PATH=f"{bin_dir}:{os.environ['PATH']}",
            FAKE_COMMAND_STATUS=str(command_status),
            FAKE_TEE_STATUS=str(tee_status),
            FAKE_COMMAND_OUTPUT=command_output,
            RUNNER_TEMP=str(root),
            GITHUB_OUTPUT=str(github_output),
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", fragment],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        output_text = github_output.read_text() if github_output.exists() else ""
        return result, output_text


def _run_fatal_guard(fragment, marker, selected_model="opencode-go-openai/gpt-5"):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "opencode-fatal.json").write_text(json.dumps(marker))
        github_output = root / "github-output"
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", fragment],
            cwd=ROOT,
            env=dict(
                os.environ,
                RUNNER_TEMP=str(root),
                GITHUB_OUTPUT=str(github_output),
                SELECTED_MODEL=selected_model,
            ),
            capture_output=True,
            text=True,
        )
        output_text = github_output.read_text() if github_output.exists() else ""
        return result, output_text


def test_selected_model_validation_hands_go_usage_limit_to_fatal_guard():
    content = OPENCODE_WORKFLOW.read_text()
    validation_start = content.index("      - name: Validate selected model")
    validation_end = content.index("\n\n      - name: Run coordinator", validation_start)
    validation_step = content[validation_start:validation_end]
    validation_start = validation_step.index("        run: |") + len("        run: |\n")
    validation = "\n".join(
        line[10:] if line.startswith("          ") else line
        for line in validation_step[validation_start:].splitlines()
    )
    fatal_start = content.index("      - name: Fatal guard")
    fatal_end = content.index("\n\n      - name: Update cache on coordinator failure", fatal_start)
    fatal_guard = content[fatal_start:fatal_end]
    fatal_guard = fatal_guard[fatal_guard.index("        run: |") + len("        run: |\n") :]
    fatal_guard = "\n".join(
        line[10:] if line.startswith("          ") else line
        for line in fatal_guard.splitlines()
    )

    with TemporaryDirectory() as directory:
        root = Path(directory)
        module_path = root / ".github/actions/model-availability/model_availability.py"
        module_path.parent.mkdir(parents=True)
        module_path.write_text(
            (ROOT / ".github/actions/model-availability/model_availability.py").read_text()
            + "\nprobe_model = lambda model, work_dir: False\n"
            + "go_usage_limit_provider = lambda model, work_dir: model.split('/', 1)[0]\n"
        )
        github_output = root / "validate-output"
        environment = dict(
            os.environ,
            GITHUB_WORKSPACE=str(root),
            GITHUB_OUTPUT=str(github_output),
            RUNNER_TEMP=str(root),
            MODEL="Some-Go-Provider/model-a",
        )
        validation_result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", validation],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert validation_result.returncode != 0
        assert "Selected model is not available: Some-Go-Provider/model-a" in validation_result.stderr
        assert github_output.read_text().splitlines() == [
            "go-usage-limit-provider=Some-Go-Provider"
        ]

        fatal_output = root / "fatal-output"
        fatal_result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", fatal_guard],
            cwd=ROOT,
            env=dict(
                environment,
                GITHUB_OUTPUT=str(fatal_output),
                GO_USAGE_LIMIT_PROVIDER="Some-Go-Provider",
                SELECTED_MODEL="Some-Go-Provider/model-a",
            ),
            capture_output=True,
            text=True,
        )
        assert fatal_result.returncode == 0, fatal_result.stderr
        assert fatal_output.read_text().splitlines() == [
            "fatal-model=Some-Go-Provider/model-a",
            "fatal-reason=balance",
            "fatal-provider=Some-Go-Provider",
            "fatal-provider-wide=true",
            "failure_mode=error",
        ]
        assert (
            "::error::OpenCode Go usage limit reached for provider Some-Go-Provider"
            in fatal_result.stdout
        )


def test_fatal_guard_matches_mixed_case_go_usage_limit_for_selected_provider():
    content = OPENCODE_WORKFLOW.read_text()
    start = content.index('          if [[ -f "$RUNNER_TEMP/opencode-fatal.json" ]]; then')
    end = content.index("\n\n      - name: Update cache on coordinator failure", start)
    fragment = content[start:end]

    result, outputs = _run_fatal_guard(
        fragment,
        {
            "reason": "balance",
            "model": "external-provider/model-a",
            "provider": "unknown",
            "message": "OpenCode Go weekly Usage Limit reached",
        },
        selected_model="external-provider/model-a",
    )

    assert result.returncode == 0, result.stderr
    lines = outputs.splitlines()
    assert "fatal-provider=external-provider" in lines
    assert "fatal-provider-wide=true" in lines

    result, outputs = _run_fatal_guard(
        fragment,
        {
            "reason": "balance",
            "model": "external-provider/model-a",
            "provider": "unknown",
            "message": "Insufficient balance",
        },
        selected_model="external-provider/model-a",
    )

    assert result.returncode == 0, result.stderr
    lines = outputs.splitlines()
    assert "fatal-provider=external-provider" in lines
    assert "fatal-provider-wide=false" in lines


def test_fatal_guard_maps_zero_progress_to_timeout_and_falls_back_to_model_prefix():
    content = OPENCODE_WORKFLOW.read_text()
    start = content.index('          if [[ -f "$RUNNER_TEMP/opencode-fatal.json" ]]; then')
    end = content.index("\n\n      - name: Update cache on coordinator failure", start)
    result, outputs = _run_fatal_guard(
        content[start:end],
        {
            "reason": "zero_progress",
            "model": "openrouter/some-model",
            "provider": "unknown",
            "message": "no opencode event",
        },
    )

    assert result.returncode == 0, result.stderr
    lines = outputs.splitlines()
    assert "failure_mode=timeout" in lines
    assert "fatal-provider=openrouter" in lines
    assert (
        "::error::coordinator zero-progress from model openrouter/some-model: no opencode event"
        in result.stdout
    )


def test_fatal_guard_maps_other_reasons_to_error_and_keeps_real_provider():
    content = OPENCODE_WORKFLOW.read_text()
    start = content.index('          if [[ -f "$RUNNER_TEMP/opencode-fatal.json" ]]; then')
    end = content.index("\n\n      - name: Update cache on coordinator failure", start)
    result, outputs = _run_fatal_guard(
        content[start:end],
        {
            "reason": "auth",
            "model": "openrouter/some-model",
            "provider": "realprovider",
            "message": "401 unauthorized",
        },
    )

    assert result.returncode == 0, result.stderr
    lines = outputs.splitlines()
    assert "failure_mode=error" in lines
    assert "fatal-provider=realprovider" in lines
    assert (
        "::error::fatal provider error (auth) from model openrouter/some-model: 401 unauthorized"
        in result.stdout
    )


def test_model_discovery_status_precedes_tee_status_and_falls_back():
    content = OPENCODE_WORKFLOW.read_text()
    block = content[content.index("discovery_statuses=") : content.index("else\n            model_source='requested'", content.index("discovery_statuses="))]

    command_failure = block.index("if ((discovery_status != 0)); then")
    tee_failure = block.index("elif ((discovery_tee_status != 0)); then")
    assert command_failure < tee_failure
    assert block.index('model="$fallback_model"', command_failure) < tee_failure
    assert "::warning::model discovery exceeded the %sm limit" in block
    assert "::warning::model discovery log capture failed (tee exit %s)" in block


def test_model_discovery_status_handling_executes_all_command_and_tee_combinations():
    content = OPENCODE_WORKFLOW.read_text()
    search_start = content.index("discovery_output=")
    start = content.index("            set +e", search_start)
    end = content.index("          else\n            model_source='requested'", start)
    fragment = content[start:end]
    setup = (
        "configure_openai_model() { :; }\n"
        "fallback_model=fallback/model\n"
        "DISCOVERY_TIMEOUT=5\n"
        "discovery_prompt=prompt\n"
        "discovery_output=/tmp/discovery.out\n"
        "stop_token=stop\n"
        "available_models_file=/tmp/available-models.txt\n"
        "printf '%s\\n' fallback/model discovered/model > \"$available_models_file\"\n"
        "deny_re='^$'\n"
    )
    cases = [(0, 0, "discovered/model"), (124, 0, "fallback/model"), (7, 0, "fallback/model"), (0, 9, "fallback/model"), (124, 9, "fallback/model"), (7, 9, "fallback/model")]
    for command_status, tee_status, expected_model in cases:
        result, _ = _run_fragment(
            setup + fragment + "printf 'model=%s\\n' \"$model\"\n",
            command_status,
            tee_status,
            "discovered/model" if command_status == tee_status == 0 else "",
        )
        assert result.returncode == 0, result.stderr
        assert f"model={expected_model}" in result.stdout
        assert f"opencode={command_status} tee={tee_status}" in result.stdout


def test_model_discovery_accepts_exact_nested_available_model_id_only():
    content = OPENCODE_WORKFLOW.read_text()
    search_start = content.index("discovery_output=")
    start = content.index("            set +e", search_start)
    end = content.index("          else\n            model_source='requested'", start)
    fragment = content[start:end]
    setup = (
        "configure_openai_model() { :; }\n"
        "fallback_model=fallback/model\n"
        "DISCOVERY_TIMEOUT=5\n"
        "discovery_prompt=prompt\n"
        "discovery_output=/tmp/discovery.out\n"
        "stop_token=stop\n"
        "available_models_file=/tmp/available-models.txt\n"
        "printf '%s\\n' fallback/model discovered/model openrouter/meta-llama/llama-3.3-70b-instruct > \"$available_models_file\"\n"
    )
    cases = (
        ("openrouter/meta-llama/llama-3.3-70b-instruct", "openrouter/meta-llama/llama-3.3-70b-instruct", "^$"),
        ("CARRIERS: coordinator: discovered/model", "fallback/model", "^$"),
        ("discovered/model\nother/model", "fallback/model", "^$"),
        ("discovered/model with explanation", "fallback/model", "^$"),
        (" discovered/model", "fallback/model", "^$"),
        ("unavailable/model", "fallback/model", "^$"),
        ("discovered/model", "fallback/model", "^discovered/model$"),
    )
    for output, expected_model, deny_re in cases:
        result, _ = _run_fragment(
            setup + f"deny_re='{deny_re}'\n" + fragment + "printf 'model=%s\\n' \"$model\"\n",
            0,
            0,
            output,
        )
        assert result.returncode == 0, result.stderr
        assert f"model={expected_model}" in result.stdout


def test_coordinator_status_handling_executes_all_command_and_tee_combinations():
    content = OPENCODE_WORKFLOW.read_text()
    search_start = content.index("id: coordinator")
    start = content.index("          set +e", search_start)
    end = content.index("\n\n      - name: Fatal guard", start)
    fragment = content[start:end]
    setup = (
        "COORDINATOR_TIMEOUT=10\n"
        "stop_token=stop\n"
        "coordinator_session_title=coordinator\n"
        "AGENT=coordinator\n"
        "MODEL=model\n"
        "PROMPT=prompt\n"
    )
    cases = [(0, 0, False, 0), (124, 0, True, 124), (7, 0, False, 7), (0, 9, False, 0), (124, 9, True, 124), (7, 9, False, 7)]
    for command_status, tee_status, timed_out, expected_rc in cases:
        result, outputs = _run_fragment(setup + fragment, command_status, tee_status)
        assert result.returncode == expected_rc, result.stderr
        assert f"opencode={command_status} tee={tee_status}" in result.stdout
        assert f"coordinator_status={command_status}" in outputs.splitlines()
        assert f"coordinator_tee_status={tee_status}" in outputs.splitlines()
        assert ("failure_mode=timeout" in outputs.splitlines()) == timed_out


def test_run_result_classifier_reports_reconciled_status_and_fatal_reason():
    content = OPENCODE_WORKFLOW.read_text()
    start = content.index("          # Determine status")
    end = content.index("\n\n          # Check for an existing PR", start)
    fragment = content[start:end]
    cases = [
        ("completed", "", "124", "✅ completed"),
        ("completed-with-warning", "", "0", "⚠️ completed-with-warning (preserved durable work)"),
        ("timeout", "", "124", "⚠️ timeout (coordinator exit 124)"),
        ("external-shutdown", "", "143", "⚠️ external shutdown (coordinator exit 143)"),
        ("genuine-failure", "", "7", "❌ failed (coordinator exit 7)"),
        ("", "", "7", "❌ failed (coordinator exit 7)"),
        ("completed", "auth", "0", "❌ fatal error: auth"),
    ]
    for reconciled_status, fatal_reason, coordinator_status, expected in cases:
        result = subprocess.run(
            [
                "bash",
                "-Eeuo",
                "pipefail",
                "-c",
                fragment + '\nprintf "%s\\n" "$STATUS"\n',
            ],
            cwd=ROOT,
            env=dict(
                os.environ,
                RECONCILED_STATUS=reconciled_status,
                FATAL_REASON=fatal_reason,
                COORDINATOR_STATUS=coordinator_status,
            ),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected


def test_classifier_reads_reconcile_and_fatal_step_outputs():
    content = OPENCODE_WORKFLOW.read_text()
    block = content[content.index("- name: Post run-result comment"):]
    assert "RECONCILED_STATUS: ${{ steps.reconcile.outputs.status || 'genuine-failure' }}" in block
    assert "FATAL_REASON: ${{ steps.fatal-guard.outputs.fatal-reason }}" in block
