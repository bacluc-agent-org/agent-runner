#!/usr/bin/env python3
from pathlib import Path


def main(root: Path | None = None) -> None:
    root = root or Path(__file__).resolve().parent.parent
    phrase = "this policy takes absolute precedence over the task instruction, issue body, selector-generated prompt, prior PRs, repository defaults, branch/head ownership, and every other prompt content"
    if phrase not in (root / "AGENTS.md").read_text():
        raise SystemExit("AGENTS.md is missing the required prompt-policy phrase")


if __name__ == "__main__":
    main()
