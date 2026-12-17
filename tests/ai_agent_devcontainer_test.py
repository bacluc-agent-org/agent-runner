import ast
import os
import subprocess
from pathlib import Path

FILES = Path(__file__).parents[1] / "deploys/development_tools/ai_agent_devcontainer/files"
CHECK = FILES / "check-ai-agent-devcontainer.sh"
INPUTS = ("Dockerfile", "compose.yml", "devcontainer.json", "init-home.sh")
SERVICE = FILES / "ai-agent-devcontainer-check.service"
TIMER = FILES / "ai-agent-devcontainer-check.timer"
DEPLOY = Path(__file__).parents[1] / "deploys/development_tools/ai_agent_devcontainer/deploy.py"


def setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    config_dir = home / "projects/provision-machines/deploys/development_tools/ai_agent_devcontainer/files"
    config_dir.mkdir(parents=True)
    for name in INPUTS:
        (config_dir / name).write_text((FILES / name).read_text())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$*" >> "$DOCKER_LOG"\n'
        'if [[ "$1" == "image" && "$2" == "inspect" ]]; then\n'
        '  [[ -f "$DOCKER_IMAGE" ]]\n'
        "  exit\n"
        "fi\n"
        'if [[ "$1" == "compose" ]]; then\n'
        '  touch "$DOCKER_IMAGE"\n'
        "fi\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    log.touch()
    return home, bin_dir, log


def run_check(tmp_path: Path, home: Path, bin_dir: Path, log: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ | {
        "HOME": str(home),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "DOCKER_LOG": str(log),
        "DOCKER_IMAGE": str(tmp_path / "docker-image"),
        "PROVISION_MACHINES_DIR": "projects/provision-machines",
    }
    return subprocess.run(["bash", str(CHECK)], env=env, cwd=tmp_path, text=True, capture_output=True, timeout=10)


def test_first_run_builds_and_writes_fingerprint(tmp_path: Path) -> None:
    home, bin_dir, log = setup(tmp_path)
    result = run_check(tmp_path, home, bin_dir, log)
    assert result.returncode == 0, result.stderr
    config_dir = home / "projects/provision-machines/deploys/development_tools/ai_agent_devcontainer/files"
    assert f"compose -f {config_dir}/compose.yml build" in log.read_text()
    fingerprint = home / ".config/ai-agent-devcontainer/build-fingerprint"
    assert fingerprint.exists()
    value = fingerprint.read_text().strip()
    assert len(value) == 64
    assert all(char in "0123456789abcdef" for char in value)


def test_unchanged_second_run_skips_build(tmp_path: Path) -> None:
    home, bin_dir, log = setup(tmp_path)
    run_check(tmp_path, home, bin_dir, log)
    fingerprint = home / ".config/ai-agent-devcontainer/build-fingerprint"
    before = fingerprint.read_text()
    log.write_text("")
    result = run_check(tmp_path, home, bin_dir, log)
    assert result.returncode == 0, result.stderr
    assert "build" not in log.read_text()
    assert "up to date" in result.stdout
    assert fingerprint.read_text() == before


def test_missing_image_triggers_rebuild_with_unchanged_fingerprint(tmp_path: Path) -> None:
    home, bin_dir, log = setup(tmp_path)
    run_check(tmp_path, home, bin_dir, log)
    fingerprint = home / ".config/ai-agent-devcontainer/build-fingerprint"
    before = fingerprint.read_text()
    (tmp_path / "docker-image").unlink()
    log.write_text("")
    result = run_check(tmp_path, home, bin_dir, log)
    assert result.returncode == 0, result.stderr
    assert "build" in log.read_text()
    assert fingerprint.read_text() == before
    assert (tmp_path / "docker-image").exists()


def test_dockerfile_change_triggers_rebuild(tmp_path: Path) -> None:
    home, bin_dir, log = setup(tmp_path)
    run_check(tmp_path, home, bin_dir, log)
    fingerprint = home / ".config/ai-agent-devcontainer/build-fingerprint"
    before = fingerprint.read_text()
    config_dir = home / "projects/provision-machines/deploys/development_tools/ai_agent_devcontainer/files"
    dockerfile = config_dir / "Dockerfile"
    dockerfile.write_text(dockerfile.read_text() + "changed\n")
    log.write_text("")
    result = run_check(tmp_path, home, bin_dir, log)
    assert result.returncode == 0, result.stderr
    assert "build" in log.read_text()
    assert fingerprint.read_text() != before


def test_systemd_units_and_stable_image() -> None:
    service = SERVICE.read_text()
    timer = TIMER.read_text()
    compose = (FILES / "compose.yml").read_text()
    assert "Type=oneshot" in service
    assert "WorkingDirectory=%h" in service
    assert "TimeoutStartSec=0" in service
    assert "ExecStart=%h/bin/check-ai-agent-devcontainer" in service
    assert "OnCalendar=hourly" in timer
    assert "RandomizedDelaySec=3600" in timer
    assert "Persistent=true" in timer
    assert "WantedBy=timers.target" in timer
    assert "image: ai-agent-devcontainer" in compose


def test_deploy_gates_user_systemd_configuration() -> None:
    deploy = ast.parse(
        (Path(__file__).parents[1] / "deploys/development_tools/ai_agent_devcontainer/deploy.py").read_text()
    )
    gated_if = next(
        node
        for node in ast.walk(deploy)
        if isinstance(node, ast.If) and "user_systemd_available" in ast.unparse(node.test)
    )
    systemd_call = next(
        node
        for node in ast.walk(gated_if)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "service"
        and any(keyword.arg == "user_mode" and ast.literal_eval(keyword.value) is True for keyword in node.keywords)
    )
    assert isinstance(systemd_call.func, ast.Attribute)
    assert isinstance(systemd_call.func.value, ast.Name)
    assert systemd_call.func.value.id == "systemd"
    destinations = [
        ast.unparse(keyword)
        for node in ast.walk(gated_if)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "put"
        for keyword in node.keywords
        if keyword.arg == "dest"
    ]
    assert destinations
    assert all(".config/systemd/user" in destination for destination in destinations)
