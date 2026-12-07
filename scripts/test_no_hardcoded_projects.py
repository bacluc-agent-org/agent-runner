"""Keep project-manager workflows and prompts fork-compatible.

The workflows consume these files at runtime, so their project owner and
numbers must not be pinned to the original repository's organization.
"""

from pathlib import Path

ROOT = Path(__file__).parents[1]
FORBIDDEN = {
    ".github/workflows/kanban-manager.yml": ["bacluc-agent-org", "|| '1'", "|| '2'"],
    ".github/workflows/standing-issue-manager.yml": ["bacluc-agent-org", "|| '1'", "|| '2'"],
    ".github/workflows/opencode.yml": ["bacluc-agent-org"],
    ".opencode/agent/kanban-manager.md": ["bacluc-agent-org", "project #2"],
    ".opencode/agent/standing-issue-manager.md": ["bacluc-agent-org", "project #2"],
    ".opencode/agent/issue-refiner.md": ["bacluc-agent-org"],
}


def test_project_manager_files_have_no_hardcoded_values():
    for path, forbidden in FORBIDDEN.items():
        content = (ROOT / path).read_text()
        for value in forbidden:
            assert value not in content, f"{path} must not contain {value!r}"


def test_project_managers_use_configured_owner_and_numbers():
    kanban = (ROOT / ".github/workflows/kanban-manager.yml").read_text()
    standing = (ROOT / ".github/workflows/standing-issue-manager.yml").read_text()

    assert "${{ vars.PROJECT_OWNER || github.repository_owner }}" in kanban
    assert "${{ vars.KANBAN_PROJECT_NUMBER }}" in kanban
    assert "if: vars.KANBAN_PROJECT_NUMBER != ''" in kanban
    assert "${{ vars.PROJECT_OWNER || github.repository_owner }}" in standing
    assert "${{ vars.STANDING_PROJECT_NUMBER }}" in standing
    assert "if: vars.STANDING_PROJECT_NUMBER != ''" in standing
