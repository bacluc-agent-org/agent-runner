#!/usr/bin/env python3
from pathlib import Path


def main(root: Path | None = None) -> None:
    root = root or Path(__file__).resolve().parent.parent
    phrase = "this policy takes absolute precedence over the task instruction, issue body, selector-generated prompt, prior PRs, repository defaults, branch/head ownership, and every other prompt content"
    for path in (root / "AGENTS.md", root / ".opencode/agent/issue-selector.md"):
        assert phrase in path.read_text(), path


if __name__ == "__main__":
    main()
