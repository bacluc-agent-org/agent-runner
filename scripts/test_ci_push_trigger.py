from pathlib import Path

ROOT = Path(__file__).parents[1]
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"


def _inline_list(value):
    assert value.startswith("[") and value.endswith("]")
    return [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]


def _workflow_triggers():
    lines = CI_WORKFLOW.read_text().splitlines()
    on_index = lines.index("on:")
    triggers = {}
    current_trigger = None
    for line in lines[on_index + 1 :]:
        if line and not line.startswith(" "):
            break
        if line.startswith("  ") and not line.startswith("    "):
            name, separator, value = line.strip().partition(":")
            if not separator:
                continue
            current_trigger = name
            triggers[current_trigger] = {}
            if value.strip():
                triggers[current_trigger]["value"] = value.strip()
        elif current_trigger and line.startswith("    "):
            key, separator, value = line.strip().partition(":")
            if separator:
                triggers[current_trigger][key] = value.strip()
    return triggers


def test_ci_workflow_retains_exact_top_level_triggers():
    assert set(_workflow_triggers()) == {"push", "pull_request", "workflow_dispatch"}


def test_ci_push_trigger_has_only_main_branch():
    push = _workflow_triggers()["push"]
    assert set(push) == {"branches"}
    assert _inline_list(push["branches"]) == ["main"]
