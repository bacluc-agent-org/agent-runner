"""Guard against accidental gitlinks in the repository tree.

A malformed gitlink (mode 160000) without a valid .gitmodules entry breaks
diagnostics checkout. This repo does not use submodules.
"""

import subprocess
from pathlib import Path


def _gitlinks(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    paths = []
    for line in result.stdout.splitlines():
        if line.startswith("160000 "):
            # format: "160000 commit <sha>\t<path>"
            _, path = line.split("\t", 1)
            paths.append(path)
    return paths


def _gitmodules_urls(root: Path) -> dict[str, str]:
    gitmodules = root / ".gitmodules"
    if not gitmodules.is_file():
        return {}
    entries: dict[str, str] = {}
    current_path = None
    current_url = None
    for raw in gitmodules.read_text().splitlines():
        line = raw.strip()
        if line.startswith("[submodule "):
            if current_path and current_url:
                entries[current_path] = current_url
            current_path = None
            current_url = None
        elif line.startswith("path = "):
            current_path = line[len("path = ") :]
        elif line.startswith("url = "):
            current_url = line[len("url = ") :]
    if current_path and current_url:
        entries[current_path] = current_url
    return entries


def test_no_unexpected_gitlinks():
    root = Path(__file__).resolve().parents[1]
    gitlinks = _gitlinks(root)
    if not gitlinks:
        return

    gitmodules = root / ".gitmodules"
    assert gitmodules.is_file(), f"gitlinks present but .gitmodules is missing: {gitlinks}"
    urls = _gitmodules_urls(root)
    for path in gitlinks:
        assert path in urls and urls[path], f"gitlink {path} missing .gitmodules url"
