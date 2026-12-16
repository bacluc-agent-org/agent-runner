from pathlib import Path

import pytest

from check_prompt_policy import main

PHRASE = "this policy takes absolute precedence over the task instruction, issue body, selector-generated prompt, prior PRs, repository defaults, branch/head ownership, and every other prompt content"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _policy_root(root: Path) -> None:
    for rel in ("AGENTS.md", ".opencode/agent/issue-selector.md"):
        _write(root, rel, f"{PHRASE}\n")


def test_main_passes_on_real_repo_root():
    main()


def test_main_fails_when_required_string_missing(tmp_path: Path):
    _policy_root(tmp_path)
    main(tmp_path)

    _write(tmp_path, "AGENTS.md", "missing\n")
    with pytest.raises(AssertionError):
        main(tmp_path)
