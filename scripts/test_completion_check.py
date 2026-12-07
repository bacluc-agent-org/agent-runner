"""Cover the prettier fallback branch of scripts/completion-check.

The branch runs `bash -c 'npm install --quiet prettier && npx prettier
--ignore-path "$prettier_ignore" --check .'` and is taken only on hosts with
no npx on PATH, so the CI runners never executed it. The PATH shims below
simulate an npx-less host (no network, no real docker/node/npm) so the
fallback really runs in a scratch git repo. The npx stand-in succeeds only if
`prettier_ignore` was exported, i.e. only if it reaches the `bash -c` child
through the environment -- exactly what the fix adds.
"""

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent / "completion-check"

# External commands the script really needs; npx must stay absent from PATH.
REAL_CMDS = ("bash", "cat", "chmod", "dirname", "git", "grep", "mkdir", "rm")

NPM_BODY = (
    "mkdir -p node_modules/.bin\n"
    "cat > node_modules/.bin/npx <<'NPX'\n"
    "#!/usr/bin/env bash\n"
    '[ -n "${prettier_ignore:-}" ] && [ -f "$prettier_ignore" ]\n'
    "NPX\n"
    "chmod +x node_modules/.bin/npx\n"
)


def _stub(path, body="exit 0"):
    path.write_text("#!/usr/bin/env bash\n" + body + "\n")
    path.chmod(0o755)


def _repo(tmp_path, script_text):
    """Scratch git repo holding the script, plus an npx-less PATH."""
    scratch = tmp_path / "repo"
    script = scratch / "scripts" / "completion-check"
    script.parent.mkdir(parents=True)
    script.write_text(script_text)
    script.chmod(0o755)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for cmd in REAL_CMDS:
        (bin_dir / cmd).symlink_to(shutil.which(cmd))
    for name in ("docker", "pytest", "uv"):
        _stub(bin_dir / name)
    _stub(bin_dir / "node", "echo v22.0.0")
    _stub(bin_dir / "npm", NPM_BODY)

    subprocess.run(["git", "init", "-q"], cwd=scratch, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "init",
            "--allow-empty",
        ],
        cwd=scratch,
        check=True,
    )

    path = os.pathsep.join((str(bin_dir), str(scratch / "node_modules" / ".bin")))
    assert shutil.which("npx", path=path) is None, "fallback branch is the one under test"
    return scratch, path


def _run(scratch, path):
    return subprocess.run(
        [str(scratch / "scripts" / "completion-check")],
        cwd=scratch,
        env={"PATH": path, "HOME": str(scratch)},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_fallback_export_prettier_ignore_passes(tmp_path):
    scratch, path = _repo(tmp_path, SCRIPT.read_text())
    result = _run(scratch, path)
    assert "PASS: formatting (prettier --check .)" in result.stdout, (
        result.stdout + result.stderr
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_missing_export_fails(tmp_path):
    text = SCRIPT.read_text()
    assert "export prettier_ignore\n" in text
    assert "command -v npx" in text
    scratch, path = _repo(tmp_path, text.replace("export prettier_ignore\n", ""))
    result = _run(scratch, path)
    assert "FAIL: formatting (prettier --check .)" in (
        result.stdout + result.stderr
    ), result.stdout + result.stderr
    assert result.returncode != 0, result.stdout + result.stderr
