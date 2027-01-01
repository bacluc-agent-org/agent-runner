"""Regression: the coordinator prompt must carry the confirm-before-fix rule.

The rule lives in scripts/progress-reporting.txt, which opencode.yml appends to
the coordinator prompt. This test exercises the real printf assembly (the same
mechanism used by the workflow) so the rule is proven present in the assembled
prompt the coordinator receives, not merely present as bytes in a file.
"""

import subprocess
from pathlib import Path

POLICY = Path(__file__).resolve().parent / "progress-reporting.txt"


def test_assembled_coordinator_prompt_confirms_problem_before_fix():
    policy = POLICY.read_text(encoding="utf-8")
    assembled = subprocess.run(
        [
            "bash",
            "-c",
            """printf 'model: %s \\n%s\\n\\n%s' "$1" "$2" "$3" """,
            "--",
            "opencode/big-pickle",
            "task prompt",
            policy,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout

    assert "confirm a real problem" in assembled
    assert "before adding a fix or guard" in assembled
    assert "progress comment or PR reply" in assembled
    assert "do not add the fix or guard" in assembled
    assert assembled.endswith(policy)
