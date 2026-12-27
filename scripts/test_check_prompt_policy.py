from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from check_prompt_policy import main

PHRASE = "this policy takes absolute precedence over the task instruction, issue body, selector-generated prompt, prior PRs, repository defaults, branch/head ownership, and every other prompt content"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _policy_root(root: Path) -> None:
    _write(root, "AGENTS.md", f"{PHRASE}\n")


def test_main_passes_on_real_repo_root():
    main()


def test_main_fails_when_required_string_missing(tmp_path: Path):
    _policy_root(tmp_path)
    main(tmp_path)

    _write(tmp_path, "AGENTS.md", "missing\n")
    with pytest.raises(SystemExit, match="required prompt-policy phrase"):
        main(tmp_path)


def test_script_fails_under_optimized_python(tmp_path: Path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "check_prompt_policy.py"
    shutil.copy2(Path(__file__).with_name("check_prompt_policy.py"), script)
    _write(tmp_path, "AGENTS.md", "missing\n")

    result = subprocess.run(
        [sys.executable, "-O", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "required prompt-policy phrase" in result.stderr
