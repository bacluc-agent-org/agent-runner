import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
WORKFLOWS = [
    ".github/workflows/opencode.yml",
    ".github/workflows/refine-issues.yml",
    ".github/workflows/review-fixes.yml",
    ".github/workflows/hourly-issue.yml",
]


def push_block(name):
    lines = (ROOT / name).read_text().splitlines()
    start = lines.index("  push:")
    block = []
    for line in lines[start + 1 :]:
        if line and not line.startswith("    "):
            break
        block.append(line)
    return "\n".join(block)


def test_push_triggers_ignore_renovate_branches():
    for name in WORKFLOWS:
        block = push_block(name)
        assert re.search(
            r'^    branches-ignore:\n      - "renovate/\*\*"$', block, re.MULTILINE
        ), f"{name} push trigger must ignore renovate/** branches"
        assert "    paths:" in block, f"{name} push trigger must keep its path filters"
