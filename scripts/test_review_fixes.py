import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/review-fixes.yml"
OPENCODE_WORKFLOW = ROOT / ".github/workflows/opencode.yml"


def _find_step_script():
    lines = WORKFLOW.read_text().splitlines()
    start = lines.index("        run: |") + 1
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("  #"))
    return "\n".join(line[10:] for line in lines[start:end]) + "\n"


def _run_find_step(prs):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        fake_gh = root / "gh"
        fake_gh.write_text(
            """#!/usr/bin/env python3
import json
import sys

if sys.argv[1] == "api":
    print("org/repo#1")
    print("org/repo#1")
    print("org/repo#2")
elif sys.argv[1:3] == ["pr", "view"]:
    number = sys.argv[3]
    fields = sys.argv[sys.argv.index("--json") + 1].split(",")
    if "body" not in fields:
        raise SystemExit("body must be requested")
    print(json.dumps(PR_DATA[number]))
else:
    raise SystemExit(f"unexpected gh call: {sys.argv}")
""",
            encoding="utf-8",
        )
        fake_gh.chmod(0o755)
        environment = dict(
            os.environ,
            PATH=f"{root}:{os.environ['PATH']}",
            GITHUB_OUTPUT=str(root / "output"),
            GITHUB_TOKEN="test-token",
            GITHUB_EVENT_NAME="schedule",
            GITHUB_REPOSITORY="org/runner",
            SEARCH_OWNER="org",
            ISSUE_REPO="org/issues",
            PR_DATA=json.dumps(prs),
        )
        fake_gh.write_text(
            fake_gh.read_text().replace(
                'if sys.argv[1] == "api":',
                f"PR_DATA = {json.dumps(prs)!r}\nPR_DATA = json.loads(PR_DATA)\n\nif sys.argv[1] == \"api\":",
            ),
            encoding="utf-8",
        )
        result = subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", _find_step_script()],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise AssertionError(result.stderr)
        output = Path(environment["GITHUB_OUTPUT"]).read_text(encoding="utf-8")
        return result, output


def _output_block(output, name):
    marker, terminator = name.split("<<")
    start = output.index(name)
    value_start = output.index("\n", start) + 1
    value_end = output.index(f"\n{terminator}", value_start)
    return output[value_start:value_end]


def test_find_step_skips_empty_or_missing_body_and_spoofed_title():
    result, output = _run_find_step(
        {
            "1": {
                "number": 1,
                "title": "Fix issues/999 via the PR title",
                "headRefName": "fix",
                "url": "https://github.com/org/repo/pull/1",
                "body": "https://github.com/org/issues/issues/42 and https://github.com/other/issues/issues/9",
            },
            "2": {
                "number": 2,
                "title": "Missing body issues/998",
                "headRefName": "missing",
                "url": "https://github.com/org/repo/pull/2",
                "body": "",
            },
            "3": {
                "number": 3,
                "title": "No body issues/997",
                "headRefName": "absent",
                "url": "https://github.com/org/repo/pull/3",
            },
        }
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(_output_block(output, "prs<<PRS_EOF")) == ["org/repo#1"]
    metadata = json.loads(_output_block(output, "pr_metadata<<META_EOF"))
    assert metadata["org/repo#1"]["issue_url"] == "https://github.com/org/issues/issues/42"
    assert metadata["org/repo#1"]["issue_number"] == "42"
    assert "issues/999" in metadata["org/repo#1"]["prompt"]
    assert metadata["org/repo#1"]["issue_number"] != "999"
    assert "https://github.com/other/issues/issues/9" not in metadata["org/repo#1"]["prompt"]
    assert "Issue: https://github.com/org/issues/issues/42" in metadata["org/repo#1"]["prompt"]
    assert all(f"org/repo#{number}" not in metadata for number in (2, 3))


def test_find_step_preserves_override_prompt_without_untrusted_issue_data():
    content = WORKFLOW.read_text()
    opencode_content = OPENCODE_WORKFLOW.read_text()
    assert 'OVERRIDE_PROMPT: ${{ inputs.prompt }}' in content
    assert '-label:\\"agent-ignore\\"' in content
    assert 'pr_metadata)[matrix.pr].prompt' in content
    assert 'issue_url: $issue_url' in content
    assert 'issue_number: ${{ fromJson(needs.find-prs.outputs.pr_metadata)[matrix.pr].issue_number }}' in content
    assert 'INPUT_ISSUE_NUMBER: ${{ inputs.issue_number }}' in opencode_content
    assert 'issue_num="$INPUT_ISSUE_NUMBER"' in opencode_content
