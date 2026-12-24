import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]


def _write_executable(path, contents):
    path.write_text(contents)
    path.chmod(0o755)


def _run_completion_check(tmp_path, docker_status=0):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts/completion-check", checkout / "scripts/completion-check")
    (checkout / ".gitignore").write_text("ignored/\n")
    (checkout / ".prettierignore").write_text("formatted-ignore/\n")
    sentinel = checkout / ".prettierignore.completion-check"
    sentinel_bytes = b"caller-owned ignore rules\r\n"
    sentinel.write_bytes(sentinel_bytes)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "ignore-path"
    _write_executable(
        bin_dir / "node",
        """#!/usr/bin/env bash
if [[ "$1" == "--version" ]]; then printf 'v22.0.0\\n'; fi
""",
    )
    _write_executable(
        bin_dir / "git",
        """#!/usr/bin/env bash
if [[ "$1" == "ls-files" ]]; then exit 0; fi
exit 1
""",
    )
    _write_executable(
        bin_dir / "docker",
        """#!/usr/bin/env bash
ignore_path=
while (($#)); do
  if [[ "$1" == "--ignore-path" ]]; then ignore_path="$2"; shift 2; continue; fi
  shift
done
if [[ -z "$ignore_path" ]]; then exit 0; fi
printf '%s' "$ignore_path" > "$CHECK_RECORD"
[[ -f "$ignore_path" ]] || exit 90
[[ "$ignore_path" != ".prettierignore.completion-check" ]] || exit 91
exit "$DOCKER_STATUS"
""",
    )
    _write_executable(bin_dir / "npx", "#!/usr/bin/env bash\nexit 0\n")
    _write_executable(bin_dir / "pytest", "#!/usr/bin/env bash\nexit 0\n")
    _write_executable(bin_dir / "uv", "#!/usr/bin/env bash\nexit 0\n")
    (checkout / ".opencode/node_modules/@opencode-ai/plugin").mkdir(parents=True)
    (checkout / "node_modules/typescript").mkdir(parents=True)

    result = subprocess.run(
        [str(checkout / "scripts/completion-check")],
        cwd=checkout,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CHECK_RECORD": str(record),
            "DOCKER_STATUS": str(docker_status),
        },
        capture_output=True,
        text=True,
    )
    return result, sentinel, sentinel_bytes, record


def test_completion_check_keeps_caller_ignore_file_and_cleans_temporary_file(tmp_path):
    result, sentinel, sentinel_bytes, record = _run_completion_check(tmp_path)

    assert result.returncode == 0, result.stderr
    assert sentinel.read_bytes() == sentinel_bytes
    generated_path = record.read_text().strip()
    assert generated_path != ".prettierignore.completion-check"
    assert not (sentinel.parent / generated_path).exists()


def test_completion_check_keeps_caller_ignore_file_and_cleans_after_failure(tmp_path):
    result, sentinel, sentinel_bytes, record = _run_completion_check(tmp_path, docker_status=17)

    assert result.returncode == 1
    assert sentinel.read_bytes() == sentinel_bytes
    generated_path = record.read_text().strip()
    assert generated_path != ".prettierignore.completion-check"
    assert not (sentinel.parent / generated_path).exists()
