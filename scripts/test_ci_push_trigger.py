import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"


def _trigger_block(name):
    lines = CI_WORKFLOW.read_text().splitlines()
    start = lines.index(f"  {name}:")
    block = []
    for line in lines[start + 1 :]:
        if line and not line.startswith("    "):
            break
        block.append(line)
    return "\n".join(block)


def test_ci_push_trigger_is_main_only():
    block = _trigger_block("push")
    assert re.search(r"^    branches:\s*\[main\]\s*$", block, re.MULTILINE)


def test_ci_pull_request_and_workflow_dispatch_triggers_present():
    lines = CI_WORKFLOW.read_text().splitlines()
    assert "  pull_request:" in lines
    assert "  workflow_dispatch:" in lines
